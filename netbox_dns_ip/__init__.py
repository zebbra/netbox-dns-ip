from netbox.plugins import PluginConfig

__version__ = '0.2.0'


class DNSIPConfig(PluginConfig):
    name = 'netbox_dns_ip'
    verbose_name = 'DNS IP'
    description = 'Set the primary IP of devices and VMs from DNS'
    version = __version__
    author = 'Stefan Grosser'
    base_url = 'dns-ip'
    min_version = '4.6.5'
    default_settings = {
        # DNS suffixes tried for the name, in order. A dotted name is asked as-is first, a bare one
        # only with these (as-is when the list is empty).
        'domains': [],
        # Address families to refresh: 4 = A record / primary IPv4, 6 = AAAA record / primary IPv6
        'families': [4],
        # Role slugs (devices and VMs) that never get a primary IP from here
        'exclude_roles': ['lwapp-ap'],
        # Tag slugs (devices and VMs) that never get a primary IP from here
        'exclude_tags': [],
        # Devices and VMs with this tag slug keep their primary IP; empty = off
        'pin_tag': 'pin-ip',
        # Devices: a new address goes onto the first of these interfaces that exists; the first one is
        # created if there is none.
        'device_interfaces': ['main', 'mgmt', 'mgmt0'],
        # VMs: the only interface, whatever its name; with several the first of these that exists; the
        # first one is created if the VM has no interface.
        'vm_interfaces': ['eth0'],
        # Objects per bulk run
        'max_objects': 500,
        # Seconds for all DNS lookups of a page; names not answered by then are reported
        'dns_timeout': 30,
    }

    def ready(self):
        super().ready()
        from . import views
        views.add_bulk_actions()


config = DNSIPConfig
