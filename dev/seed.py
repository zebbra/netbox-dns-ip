# Demo data. Names under root-servers.net resolve in public DNS, so the buttons work without a DNS server.
# Idempotent.
from dcim.models import Device, DeviceRole, DeviceType, Interface, Manufacturer, Site, VirtualChassis
from extras.models import Tag
from ipam.models import IPAddress, Prefix
from virtualization.models import Cluster, ClusterType, VirtualMachine, VMInterface


def get(model_cls, **kw):
    defaults = kw.pop('defaults', {})
    return model_cls.objects.get_or_create(**kw, defaults=defaults)[0]


site = get(Site, name='Bern', defaults={'slug': 'bern'})
mf = get(Manufacturer, name='Generic', defaults={'slug': 'generic'})
dtype = get(DeviceType, manufacturer=mf, model='Switch 48', defaults={'slug': 'switch-48'})
switch = get(DeviceRole, name='Switch', defaults={'slug': 'switch'})
ap = get(DeviceRole, name='Access point', defaults={'slug': 'lwapp-ap'})
cluster = get(Cluster, name='Prod', defaults={'type': get(ClusterType, name='VMware', defaults={'slug': 'vmware'})})
pin = get(Tag, slug='pin-ip', defaults={'name': 'pin-ip'})
for prefix in ('10.0.0.0/8', '10.0.0.0/24', '2001:db8::/64', '198.41.0.0/24'):
    get(Prefix, prefix=prefix)


def device(name, role=switch, **kw):
    return get(Device, name=name, defaults={'site': site, 'device_type': dtype, 'role': role, **kw})


def vm(name, *interfaces):
    obj = get(VirtualMachine, name=name, defaults={'cluster': cluster})
    for i in interfaces:
        get(VMInterface, virtual_machine=obj, name=i)
    return obj


vm('a.root-servers.net', 'eth0')
device('k.root-servers.net')
vm('vm-new', 'eth0')
vm('vm-two', 'ens1', 'ens2')
vm('vm-eth', 'ens1', 'eth0')
vm('vm-none')
vm('vm-taken', 'eth0')
vm('vm-multi', 'eth0')
vm('vm-nodns', 'eth0')
vm('vm-pinned', 'eth0').tags.add(pin)
device('sw-new')
device('ap-01', role=ap)
holder = device('sw-holder')
eth = get(Interface, device=holder, name='Vlan1', defaults={'type': 'virtual'})
get(IPAddress, address='10.0.0.50/24', defaults={'assigned_object': eth})
get(IPAddress, address='10.0.0.60/24')
master, member, node = device('stack-1'), device('stack-2'), device('ha-2')
vc = get(VirtualChassis, name='stack')
for position, d in enumerate((master, member, node), 1):
    Device.objects.filter(pk=d.pk).update(virtual_chassis=vc, vc_position=position)
VirtualChassis.objects.filter(pk=vc.pk).update(master=master)
print('seeded')
