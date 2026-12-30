# End-to-end checks against the seeded demo with a fake DNS, rolled back at the end. Inside the container:
#   docker compose exec netbox sh -c '/opt/netbox/venv/bin/python /opt/netbox/netbox/manage.py shell < /demo/smoke.py'
import re
import sys
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import Client

from core.models import ObjectChange, ObjectType
from dcim.models import Device, Interface
from extras.models import Tag
from ipam.models import IPAddress
from users.models import ObjectPermission
from virtualization.models import VirtualMachine

settings.ALLOWED_HOSTS = [*settings.ALLOWED_HOSTS, 'testserver']
User = get_user_model()
DNS = {
    ('vm-new', 4): ['10.0.0.10'], ('vm-new', 6): ['2001:db8::10'], ('vm-two', 4): ['10.0.0.11'],
    ('vm-none', 4): ['10.0.0.12'], ('vm-eth', 4): ['10.0.0.16'], ('vm-taken', 4): ['10.0.0.50'], ('vm-multi', 4): ['10.0.0.13', '10.0.0.14'],
    ('vm-pinned', 4): ['10.0.0.15'], ('sw-new', 4): ['10.0.0.60'], ('ap-01', 4): ['10.0.0.17'],
    ('stack-1', 4): ['10.0.0.20'], ('stack-2', 4): ['10.0.0.20'], ('ha-2', 4): ['10.0.0.21'],
}

CNAMES = {}


def lookup(fqdn, family):
    name = fqdn.removesuffix('.example.com.')
    return DNS.get((name, family), []), CNAMES.get(name, fqdn.rstrip('.'))


failed = 0


def check(cond, msg):
    global failed
    print(('ok   ' if cond else 'FAIL ') + msg)
    failed += not cond


def tokens(html, checked=False):
    return re.findall(r'name="apply" value="([^"]+)"[^>]*' + (' checked>' if checked else '>'), html)


class Rollback(Exception):
    pass


try:
    with transaction.atomic(), mock.patch('netbox_dns_ip.dns.lookup', lookup):
        c = Client()
        c.force_login(User.objects.get(username='admin'))
        V = {v.name: v for v in VirtualMachine.objects.all()}
        D = {d.name: d for d in Device.objects.all()}

        def page(obj):
            r = c.get(f'{obj.get_absolute_url()}refresh-ip/')
            assert r.status_code == 200, r.status_code
            return r.content.decode()

        def apply(obj, toks):
            return c.post(f'{obj.get_absolute_url()}refresh-ip/', {'_apply': '1', 'apply': toks}, follow=True)

        for obj in (V['vm-new'], D['sw-new']):
            check(f'{obj.get_absolute_url()}refresh-ip/' in c.get(obj.get_absolute_url()).content.decode(),
                  f'button on {obj}')
        for url in ('/dcim/devices/', '/virtualization/virtual-machines/'):
            check(f'formaction="{url}refresh-ip/' in c.get(url).content.decode(), f'bulk button on {url}')

        # Single VM, both families
        vm = V['vm-new']
        toks = tokens(page(vm), checked=True)
        check(len(toks) == 2, 'preview offers A and AAAA')
        vm.refresh_from_db()
        check(vm.primary_ip4 is None and not IPAddress.objects.filter(address='10.0.0.10/24').exists(),
              'preview writes nothing')
        apply(vm, toks)
        vm.refresh_from_db()
        check(str(vm.primary_ip4) == '10.0.0.10/24' and str(vm.primary_ip6) == '2001:db8::10/64',
              'both primary IPs set, mask of the smallest prefix')
        check(vm.primary_ip4.assigned_object.name == 'eth0', 'address on the only interface')
        change = ObjectChange.objects.filter(changed_object_id=vm.pk, action='update').first()
        check(change and change.user.username == 'admin', 'changelog')
        check(not tokens(page(vm)) and 'unchanged' in page(vm), 'unchanged afterwards')

        # Stale preview, then replace
        DNS['vm-new', 4] = ['10.0.0.30']
        old = tokens(page(vm))
        DNS['vm-new', 4] = ['10.0.0.31']
        r = apply(vm, old)
        vm.refresh_from_db()
        check('changed since the preview' in r.content.decode() and str(vm.primary_ip4) == '10.0.0.10/24',
              'stale preview is not applied')
        apply(vm, tokens(page(vm)))
        vm.refresh_from_db()
        check(str(vm.primary_ip4) == '10.0.0.31/24' and str(vm.primary_ip6) == '2001:db8::10/64', 'replace')

        # Refusals
        for obj, text in ((V['vm-two'], 'several interfaces'), (V['vm-taken'], 'is already assigned to'), (V['vm-multi'], 'several addresses'),
                          (V['vm-nodns'], 'no A record'), (V['vm-pinned'], 'is pinned'), (D['ap-01'], 'is excluded'),
                          (D['stack-2'], 'belongs on its master')):
            html = page(obj)
            check(text in html and not tokens(html), f'{obj}: {text}')
        check('sw-holder' in page(V['vm-taken']) and 'Vlan1' in page(V['vm-taken']), 'holder is shown')

        # VM interfaces: eth0 among several, created if there is none
        for name in ('vm-eth', 'vm-none'):
            obj = V[name]
            apply(obj, tokens(page(obj)))
            obj.refresh_from_db()
            check(obj.primary_ip4 is not None and obj.primary_ip4.assigned_object.name == 'eth0', f'{name}: on eth0')

        # Device: existing free address, created interface; HA member with its own address
        sw = D['sw-new']
        apply(sw, tokens(page(sw)))
        sw.refresh_from_db()
        check(str(sw.primary_ip4) == '10.0.0.60/24' and sw.primary_ip4.assigned_object.name == 'main'
              and IPAddress.objects.filter(address__net_host='10.0.0.60').count() == 1, 'device: free address reused, main created')
        check(len(tokens(page(D['ha-2']))) == 1, 'HA member with its own address')

        # Bulk: all matching the filter, replacements not ticked
        DNS['vm-new', 4], DNS['vm-nodns', 4] = ['10.0.0.32'], ['10.0.0.33']
        url = '/virtualization/virtual-machines/refresh-ip/'
        html = c.post(url + '?name__isw=vm-', {'_all': '1'}).content.decode()
        check('a.root-servers.net' not in html, 'select all follows the list filter')
        ticked = tokens(html, checked=True)
        check(len(tokens(html)) == 2 and len(ticked) == 1, 'bulk: set ticked, replace not')
        c.post(url, {'_apply': '1', 'apply': ticked, 'pk': [v.pk for v in V.values()]})
        vm.refresh_from_db()
        V['vm-nodns'].refresh_from_db()
        check(str(V['vm-nodns'].primary_ip4) == '10.0.0.33/24' and str(vm.primary_ip4) == '10.0.0.31/24',
              'bulk applies only ticked rows')

        # CNAME: warned about, not ticked in bulk, and a preview without the warning is not applied
        DNS['vm-nodns', 4] = ['10.0.0.34']
        obj = V['vm-nodns']
        obj.primary_ip4 = None
        obj.save()
        old = tokens(page(obj))
        CNAMES['vm-nodns'] = 'service-vip.example.com'
        r = apply(obj, old)
        obj.refresh_from_db()
        check('changed since the preview' in r.content.decode() and obj.primary_ip4 is None,
              'CNAME since the preview is not applied')
        html = c.post(url, {'pk': [obj.pk, V['vm-pinned'].pk]}).content.decode()
        check('CNAME</span> &rarr; service-vip.example.com' in html and len(tokens(html)) == 1
              and not tokens(html, checked=True), 'bulk: CNAME shown, not ticked')
        apply(obj, tokens(page(obj), checked=True))
        obj.refresh_from_db()
        check(str(obj.primary_ip4) == '10.0.0.34/24', 'CNAME applied when ticked')

        # exclude_tags: off by default, then nothing is offered for the tagged object
        DNS['vm-nodns', 4] = ['10.0.0.35']
        obj.tags.add(Tag.objects.create(name='fixme-cname', slug='fixme-cname'))
        check(len(tokens(page(obj))) == 1, 'tag not configured: not excluded')
        old = tokens(page(obj))
        with mock.patch.dict(settings.PLUGINS_CONFIG['netbox_dns_ip'], {'exclude_tags': ['fixme-cname']}):
            html = page(obj)
            check('Tag fixme-cname is excluded' in html and not tokens(html), 'tag in exclude_tags: excluded')
            apply(obj, old)
            obj.refresh_from_db()
            check(str(obj.primary_ip4) == '10.0.0.34/24', 'excluded since the preview: not applied')

        # Permissions: no change permission; change on devices but not allowed to add interfaces
        user = User.objects.create_user('limited', password='x')
        c.force_login(user)
        check(c.get(f'{sw.get_absolute_url()}refresh-ip/').status_code == 403, '403 without change permission')
        perm = ObjectPermission.objects.create(name='devices', actions=['view', 'change'])
        perm.object_types.set([ObjectType.objects.get_for_model(Device)])
        perm.users.add(user)
        c.force_login(User.objects.get(pk=user.pk))
        ha = D['ha-2']
        r = apply(ha, tokens(page(ha)))
        ha.refresh_from_db()
        check('You may not add interfaces' in r.content.decode() and ha.primary_ip4 is None
              and not Interface.objects.filter(device=ha).exists(), 'missing add permission: nothing written')
        raise Rollback
except Rollback:
    pass
print(f'{failed} failed' if failed else 'all ok')
sys.exit(1 if failed else 0)
