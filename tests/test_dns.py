import importlib.util
import socket
import sys
import time
from pathlib import Path

import pytest

# Loaded by path: importing the package needs NetBox
spec = importlib.util.spec_from_file_location('dns_ip_dns', Path(__file__).parent.parent / 'netbox_dns_ip' / 'dns.py')
dns = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = dns
spec.loader.exec_module(dns)


@pytest.mark.parametrize('name, domains, expected', [
    ('web', [], ['web.']),
    ('web', ['a.ch', '.b.ch.'], ['web.a.ch.', 'web.b.ch.']),
    ('web.a.ch', ['a.ch', 'b.ch'], ['web.a.ch.', 'web.a.ch.b.ch.']),
    ('WEB.A.CH.', ['a.ch'], ['WEB.A.CH.']),
    ('', ['a.ch'], []),
    (None, [], []),
])
def test_candidates(name, domains, expected):
    assert dns.candidates(name, domains) == expected


def fake(monkeypatch, table):
    def getaddrinfo(host, port, family=0, type=0):
        value = table.get((host, family), socket.gaierror(socket.EAI_NONAME, 'unknown'))
        if isinstance(value, Exception):
            raise value
        return [(family, type, 6, '', (ip, 0)) for ip in value]
    monkeypatch.setattr(dns.socket, 'getaddrinfo', getaddrinfo)


def test_families_and_suffixes(monkeypatch):
    fake(monkeypatch, {('web.b.ch.', socket.AF_INET): ['10.0.0.1'], ('web.b.ch.', socket.AF_INET6): ['2001:db8::1']})
    result = dns.resolve_all(['web', 'nope'], [4, 6], ['a.ch', 'b.ch'])
    assert result['web', 4] == dns.Answer(['10.0.0.1'], 'web.b.ch')
    assert result['web', 6].ips == ['2001:db8::1']
    assert result['nope', 4] == dns.Answer()


def test_failure_is_not_a_missing_record(monkeypatch):
    fake(monkeypatch, {('web.', socket.AF_INET): socket.gaierror(socket.EAI_AGAIN, 'try again')})
    assert 'try again' in dns.resolve('web', 4, []).error


def test_loopback_refused(monkeypatch):
    fake(monkeypatch, {('web.', socket.AF_INET): ['127.0.0.1']})
    assert dns.resolve('web', 4, []).error and not dns.resolve('web', 4, []).ips


def test_overall_timeout(monkeypatch):
    monkeypatch.setattr(dns, 'lookup', lambda *a: time.sleep(1))
    start = time.monotonic()
    assert 'timed out' in dns.resolve_all(['web'], [4], [], timeout=0.1)['web', 4].error
    assert time.monotonic() - start < 0.9
