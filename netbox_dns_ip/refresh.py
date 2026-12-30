"""Plan and apply the primary IP of a device or VM from its DNS name."""
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction

from dcim.models import Device, Interface
from ipam.models import IPAddress, Prefix
from netbox.context import events_queue
from virtualization.models import VMInterface

from .dns import RECORDS, Answer, resolve_all


def setting(name):
    return settings.PLUGINS_CONFIG['netbox_dns_ip'][name]


class RefreshError(Exception):
    pass


@dataclass
class Plan:
    """What happens to one address family of one object. action: set, replace, unchanged, none or error."""
    obj: object
    family: int
    action: str = 'none'
    old: IPAddress = None
    ip: str = ''               # the address DNS returned
    address: str = ''          # ip with mask
    fqdn: str = ''
    cname: str = ''            # fqdn is an alias for this name: the address may be a service or VIP
    ip_obj: IPAddress = None   # existing NetBox address, None: is created
    interface: object = None   # None with interface_name set: is created
    interface_name: str = ''
    assign: bool = False       # the address is put onto the interface (else it is there already)
    error: str = ''
    holder: object = None      # what the address is assigned to, if to something else

    @property
    def changes(self):
        return self.action in ('set', 'replace')

    @property
    def record(self):
        return RECORDS[self.family]

    @property
    def token(self):
        """Identifies what the user saw in the preview; a plan that differs by now is not applied."""
        return '|'.join(str(v) for v in (
            self.obj.pk, self.family, self.old.pk if self.old else '', self.address,
            self.ip_obj.pk if self.ip_obj else '', self.interface.pk if self.interface else '', self.interface_name,
            self.cname,
        ))


def is_vc_member(obj):
    """A virtual chassis member other than the master."""
    vc = getattr(obj, 'virtual_chassis', None)
    return vc is not None and vc.master_id != obj.pk


def refusal(obj):
    """Why this object is left alone, or None."""
    if not obj.name:
        return 'It has no name.'
    if obj.role and obj.role.slug in setting('exclude_roles'):
        return f'Role {obj.role} is excluded.'
    excluded = setting('exclude_tags')
    if tag := next((t for t in obj.tags.all() if t.slug in excluded), None):
        return f'Tag {tag} is excluded.'
    pin = setting('pin_tag')
    if pin and any(t.slug == pin for t in obj.tags.all()):
        return f'The primary IP is pinned (tag {pin}).'
    return None


def own_interfaces(obj):
    return obj.vc_interfaces() if isinstance(obj, Device) else obj.interfaces.all()


def is_own(obj, interface):
    model = Interface if isinstance(obj, Device) else VMInterface
    return isinstance(interface, model) and own_interfaces(obj).filter(pk=interface.pk).exists()


def target_interface(obj):
    """(interface, name) for an address that is not assigned yet; interface None: to be created."""
    is_device = isinstance(obj, Device)
    names = setting('device_interfaces' if is_device else 'vm_interfaces')
    interfaces = list(obj.interfaces.all())
    if not is_device and len(interfaces) == 1:
        return interfaces[0], interfaces[0].name
    existing = {i.name.lower(): i for i in interfaces}
    for name in names:
        if found := existing.get(name.lower()):
            return found, found.name
    if not is_device and interfaces:
        raise RefreshError('The VM has several interfaces: assign the address by hand.')
    if not names:
        raise RefreshError('No interface to put the address on, and none configured to create.')
    return None, names[0]


def with_mask(ip, vrf):
    """ip with the mask of the smallest prefix around it, preferably in the VRF; a host mask without any."""
    prefixes = Prefix.objects.filter(prefix__net_contains_or_equals=ip)
    lengths = [p.prefix.prefixlen for p in prefixes.filter(vrf=vrf)] or [p.prefix.prefixlen for p in prefixes]
    return f'{ip}/{max(lengths, default=128 if ":" in ip else 32)}'


def make_plan(obj, family, answers):
    plan = Plan(obj, family, old=getattr(obj, f'primary_ip{family}'))
    try:
        _fill(plan, answers)
    except RefreshError as e:
        plan.action, plan.error = 'error', str(e)
    return plan


def _fill(plan, answers):
    obj, family = plan.obj, plan.family
    if reason := refusal(obj):
        raise RefreshError(reason)
    answer = answers.get((obj.name, family), Answer(error='Not looked up.'))
    plan.fqdn, plan.cname = answer.fqdn, answer.cname
    if answer.error:
        raise RefreshError(answer.error)
    if not answer.ips:
        return  # no record: nothing to do, the primary IP stays
    old = str(plan.old.address.ip) if plan.old else None
    if old in answer.ips:
        plan.action, plan.ip = 'unchanged', old
        return
    if len(answer.ips) > 1:
        raise RefreshError(f'{answer.fqdn} has several addresses: {", ".join(answer.ips)}')
    plan.ip = ip = answer.ips[0]

    if is_vc_member(obj) and (master := obj.virtual_chassis.master):
        # HA nodes with their own address are fine, stack members with the name of the chassis are not
        taken = answers.get((master.name, family), Answer()).ips
        master_ip = getattr(master, f'primary_ip{family}')
        if ip in (taken or ([str(master_ip.address.ip)] if master_ip else [])):
            raise RefreshError(f'{ip} is the address of the virtual chassis, it belongs on its master {master}.')

    existing = list(IPAddress.objects.filter(address__net_host=ip))
    mine = [i for i in existing if i.assigned_object and is_own(obj, i.assigned_object)]
    if mine:
        plan.ip_obj, plan.interface = mine[0], mine[0].assigned_object
        plan.interface_name = plan.interface.name
    else:
        if held := next((i for i in existing if i.assigned_object), None):
            plan.ip_obj, plan.holder = held, held.assigned_object
            raise RefreshError(f'{ip} is already assigned')
        if len(existing) > 1:
            raise RefreshError(f'{ip} exists {len(existing)} times in NetBox, none of them assigned.')
        plan.interface, plan.interface_name = target_interface(obj)
        plan.ip_obj = existing[0] if existing else None
        plan.assign = True
    plan.address = str(plan.ip_obj.address) if plan.ip_obj else with_mask(ip, getattr(plan.interface, 'vrf', None))
    plan.action = 'replace' if plan.old else 'set'


def make_plans(objects):
    families = setting('families')
    names = [o.name for o in objects if not refusal(o)]
    names += [o.virtual_chassis.master.name for o in objects if is_vc_member(o) and o.virtual_chassis.master]
    answers = resolve_all([n for n in names if n], families, setting('domains'), setting('dns_timeout'))
    return [make_plan(o, f, answers) for o in objects for f in families]


def _save(user, instance, action):
    """Validate, save and enforce the user's object permissions, constraints included."""
    meta = instance._meta
    if not user.has_perm(f'{meta.app_label}.{action}_{meta.model_name}'):
        raise RefreshError(f'You may not {action} {meta.verbose_name_plural}.')
    instance.full_clean()
    instance.save()
    if not type(instance).objects.restrict(user, action).filter(pk=instance.pk).exists():
        raise RefreshError(f'You may not {action} the {meta.verbose_name} {instance}.')


def apply_plan(plan, user):
    """Write one plan; all or nothing. Raises RefreshError."""
    queued = dict(events_queue.get())
    try:
        with transaction.atomic():
            _write(plan, user)
    except (RefreshError, ValidationError) as e:
        events_queue.set(queued)  # no webhooks for what was rolled back
        raise RefreshError('; '.join(e.messages) if isinstance(e, ValidationError) else str(e)) from e


def _write(plan, user):
    interface, ip_obj = plan.interface, plan.ip_obj
    if interface is None:
        if isinstance(plan.obj, Device):
            interface = Interface(device=plan.obj, name=plan.interface_name, type='other')
        else:
            interface = VMInterface(virtual_machine=plan.obj, name=plan.interface_name)
        _save(user, interface, 'add')
    if ip_obj is None:
        _save(user, ip_obj := IPAddress(
            address=plan.address, vrf=interface.vrf, status='active', assigned_object=interface), 'add')
    elif plan.assign:
        ip_obj.snapshot()
        ip_obj.assigned_object = interface
        _save(user, ip_obj, 'change')
    # Fresh from the database: the other address family may have been saved just before
    obj = type(plan.obj).objects.get(pk=plan.obj.pk)
    obj.snapshot()
    setattr(obj, f'primary_ip{plan.family}', ip_obj)
    _save(user, obj, 'change')
