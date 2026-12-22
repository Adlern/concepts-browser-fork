"""The directory search behind *Add user*, against ldap3's in-memory directory.

Every word of the query has to match, in any order and with other names in between; special
characters are searched for literally.

Run: uv run python tests/ldap_search_smoke.py
"""
import os
import sys
import tempfile

os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/ldap.db"
os.environ["LDAP_ENABLED"] = "true"
os.environ["LDAP_SEARCH_BASE"] = "cn=people,dc=example"
os.environ["LDAP_GUID_ATTRIBUTE"] = "employeeNumber"
os.environ["LDAP_SEARCH_BIND_DN"] = "uid=reader,cn=people,dc=example"
os.environ["LDAP_SEARCH_BIND_PASSWORD"] = "pw"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ldap3 import MOCK_SYNC, Connection, Server  # noqa: E402

from api import ldap_auth  # noqa: E402

PEOPLE = {
    "emuster": "Erika Maria Muster",
    "emeier": "Erika Meier",
    "amuster": "Anna Muster",
}


def _connection(server, user=None, password=None, auto_bind=True):
    conn = Connection(Server("mock"), user=user, password=password, client_strategy=MOCK_SYNC)
    conn.strategy.add_entry(user, {"uid": "reader", "userPassword": password, "sn": "reader"})
    for i, (uid, cn) in enumerate(PEOPLE.items()):
        conn.strategy.add_entry(
            f"uid={uid},cn=people,dc=example",
            {"uid": uid, "cn": cn, "sn": cn.split()[-1], "employeeNumber": str(i),
             "objectClass": "inetOrgPerson"},
        )
    conn.bind()
    return conn


ldap_auth.Connection = _connection


def find(query):
    return sorted(i.uid for i in ldap_auth.search_directory(query))


CASES = {
    "Erika Maria Muster": ["emuster"],
    "Erika Muster": ["emuster"],
    "muster  erika": ["emuster"],
    "Muster, Erika": ["emuster"],
    "Eri Must": ["emuster"],
    "emuster Maria": ["emuster"],  # username and name mixed
    "Muster": ["amuster", "emuster"],
    "Erika": ["emeier", "emuster"],
    "Erika Schmidt": [],
    " , ": [],
    "": [],
}
for query, want in CASES.items():
    got = find(query)
    assert got == want, (query, got, want)

# Special characters arrive escaped. Checked on the filter: the in-memory directory unescapes too
# early and would treat an escaped `*` as a wildcard.
sent = []
ldap_auth._search = lambda search_filter, limit: sent.append(search_filter) or []
find("*")
find("a )(uid=*")
assert sent == [
    r"(|(uid=*\2a*)(cn=*\2a*))",
    r"(&(|(uid=*a*)(cn=*a*))(|(uid=*\29\28uid=\2a*)(cn=*\29\28uid=\2a*)))",
], sent

print("OK: ldap search smoke passed")
