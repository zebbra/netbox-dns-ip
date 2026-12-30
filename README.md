# netbox-dns-ip

Set the primary IP of NetBox devices and virtual machines from DNS, with a preview.

- **Refresh IP** button on every device and VM
- **Refresh IP** next to the bulk buttons of the device and VM lists, with "select all N matching query"

The name is looked up in DNS (A, optionally AAAA). The preview shows what would be set or replaced; only ticked rows are written, and only if DNS and NetBox still match the preview. In bulk, replacements and CNAMEs are not ticked by default.

## Rules

| Case | Result |
|---|---|
| Address already on the device or VM | becomes the primary IP |
| Address free, or not in NetBox yet | assigned to an interface (below); a new one gets the mask of the smallest prefix around it |
| Address assigned to something else | error with a link to the holder, never moved |
| Several records | unchanged if the primary IP is one of them, else error |
| CNAME | followed, with a warning in the preview: the address may belong to a service or another host |
| No record | nothing changes |
| Role in `exclude_roles`, tag in `exclude_tags`, tag `pin_tag` | left alone |
| Virtual chassis member | only with an address of its own, not the one of the master |

Interface for an address that is not assigned yet:

- **VM:** its only interface; with several, the first existing of `vm_interfaces`, else an error; without any, the first one is created
- **Device:** the first existing of `device_interfaces`; the first one is created if there is none

A replaced address stays on its interface, it is just no longer primary.

## Install

```sh
pip install git+https://github.com/zebbra/netbox-dns-ip.git@v0.2.0
```

## Configuration

```python
PLUGINS = ["netbox_dns_ip"]
PLUGINS_CONFIG = {
    "netbox_dns_ip": {
        "domains": ["example.com"],  # suffixes for the name; a bare name is only tried with these
        "families": [4],             # [4, 6] to refresh the primary IPv6 from AAAA too
        "exclude_roles": ["lwapp-ap"],  # role slugs, devices and VMs
        "exclude_tags": [],          # tag slugs, devices and VMs
        "pin_tag": "pin-ip",
        "device_interfaces": ["main", "mgmt", "mgmt0"],
        "vm_interfaces": ["eth0"],
        "max_objects": 500,
        "dns_timeout": 30,           # seconds for all lookups of a page
    }
}
```

The values other than `domains` are the defaults. No database migrations. The NetBox server needs a DNS resolver that knows the names.

Permissions: *change* on the device or VM, plus *add*/*change* on IP addresses and *add* on interfaces where these are written.

## Development

```sh
uvx pytest tests         # DNS logic, no NetBox needed
cd dev
docker compose up -d     # http://localhost:8016, admin / admin
docker compose exec netbox sh -c "/opt/netbox/venv/bin/python /opt/netbox/netbox/manage.py shell < /demo/smoke.py"
```

Code changes need `docker compose up -d --force-recreate netbox`. The smoke test uses a fake DNS and rolls back. Tested with NetBox 4.6.5 and 4.7.7.
