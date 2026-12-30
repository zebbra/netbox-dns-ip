"""Forward lookups. No NetBox imports, so this is testable on its own."""
import ipaddress
import socket
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field

FAMILIES = {4: socket.AF_INET, 6: socket.AF_INET6}
RECORDS = {4: 'A', 6: 'AAAA'}
# "No such name" and "name exists, but not with this record type"; anything else is a DNS failure
NOT_FOUND = {socket.EAI_NONAME, getattr(socket, 'EAI_NODATA', socket.EAI_NONAME)}


@dataclass
class Answer:
    ips: list = field(default_factory=list)
    fqdn: str = ''
    cname: str = ''  # the name fqdn is an alias for, at the end of the chain
    error: str = ''


def candidates(name, domains):
    """
    FQDNs to try, absolute, so the search list of the system (in Kubernetes: cluster services) is not used.
    """
    name = (name or '').strip().rstrip('.')
    if not name:
        return []
    domains = [d.strip('.') for d in domains if d.strip('.')]
    names = [name] if '.' in name or not domains else []
    names += [f'{name}.{d}' for d in domains if not name.lower().endswith(f'.{d.lower()}')]
    return [f'{n}.' for n in names]


def lookup(fqdn, family):
    """(addresses, canonical name); the resolver follows CNAMEs, the canonical name is the end of the chain."""
    try:
        infos = socket.getaddrinfo(
            fqdn, None, family=FAMILIES[family], type=socket.SOCK_STREAM, flags=socket.AI_CANONNAME)
    except socket.gaierror as e:
        if e.errno in NOT_FOUND:
            return [], ''
        raise
    except UnicodeError:  # not a possible DNS name
        return [], ''
    canonical = next((info[3] for info in infos if info[3]), '')  # only in the first entry
    return sorted({info[4][0] for info in infos}), canonical.rstrip('.')


def usable(ip):
    ip = ipaddress.ip_address(ip.split('%')[0])
    return not (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast)


def resolve(name, family, domains):
    """The addresses of the first candidate that has any."""
    for fqdn in candidates(name, domains):
        shown = fqdn.rstrip('.')
        try:
            ips, canonical = lookup(fqdn, family)
        except OSError as e:
            return Answer(fqdn=shown, error=f'DNS lookup of {shown} failed: {e.strerror or e}')
        if ips:
            cname = canonical if canonical.lower() != shown.lower() else ''
            if bad := [ip for ip in ips if not usable(ip)]:
                return Answer(fqdn=shown, cname=cname, error=f'{shown} resolves to {", ".join(bad)}')
            return Answer(ips=ips, fqdn=shown, cname=cname)
    return Answer()


def resolve_all(names, families, domains, timeout=30):
    """{(name, family): Answer} for all names, in parallel and within timeout seconds overall."""
    pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix='dns-ip')
    try:
        futures = {pool.submit(resolve, n, f, domains): (n, f) for n in set(names) for f in families}
        done, _ = wait(futures, timeout=timeout)
        return {
            key: future.result() if future in done else Answer(error='DNS lookup timed out')
            for future, key in futures.items()
        }
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
