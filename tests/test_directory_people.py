# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who is who in a directory (the audit of 24. 12. 2026, A1-11, 14, 25, 27, 28): somebody moved keeps the account, a
namesake gets none of somebody else's, nobody's work goes with a colleague who left; names in one form; certificates."""
from __future__ import annotations

import datetime
import ipaddress
import socket
import ssl
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import select

from flowyard import directory_check, groups, projects, trash
from flowyard.auth import dn, ldap, oidc
from flowyard.auth import settings as sign_in
from flowyard.credentials import access, service, sharing
from flowyard.models import AuditEvent, Credential, GroupMember, Project, ProjectMember, User, utcnow
from flowyard.projects import Invalid
from flowyard.secret_box import SecretBox
from tests._world import add_user
from tests.fake_ldap import Directory, person

BOX = SecretBox("Zm9yLXRoZS10ZXN0cy1vbmx5LW5vdC1hLXNlY3JldCE=")
PEOPLE = "ou=people,dc=x"


@pytest.fixture(autouse=True)
def nothing_remembered():
    ldap._silent.clear()
    yield


@pytest.fixture
def instance(database):
    with database.session() as db:
        olivia = add_user(db, "Olivia", "admin")
        return database, olivia.id


def turn_on(database, directory):
    with database.session() as db:
        sign_in.save_ldap(db, sign_in.SystemActor(), {
            "enabled": True, "server_url": directory.url, "security": "none", "bind_dn": "cn=flowyard,dc=x",
            "bind_password": "service-password", "base_dn": "dc=x"}, box=BOX, ip=None)


def comes(database, name, password=None):
    """The number of the account that signed in, or the name of the refusal."""
    with database.session() as db:
        try:
            found = ldap.authenticate(db, name, password or f"{name}-password", ip=None, directory=ldap.Ldap3Directory(
                sign_in.load_ldap(db), sign_in.ldap_bind_password(db, BOX)))
            return found.id
        except Exception as error:  # noqa: BLE001 - its name is what the test looks at
            db.commit()
            return getattr(error, "reason", type(error).__name__)


def check(database):
    with database.session() as db:
        return directory_check.run(db, ldap.Ldap3Directory(sign_in.load_ldap(db), sign_in.ldap_bind_password(db, BOX)))


def known_as(database, user_id):
    with database.session() as db:
        found = db.get(User, user_id)
        return found and (found.external_id, found.directory_number)


# --- moved, renamed, a namesake --------------------------------------------------------------------------------------------------------

def test_somebody_moved_in_the_directory_keeps_the_account(instance):
    database, _olivia = instance
    bob = person("bob", entryUUID="AAAA-1")
    directory = Directory({f"uid=bob,{PEOPLE}": bob, f"uid=eva,{PEOPLE}": person("eva", entryUUID="aaaa-2")})
    turn_on(database, directory)
    account = comes(database, "bob")
    assert known_as(database, account) == (f"uid=bob,{PEOPLE}", "aaaa-1")
    directory.people = {f"uid=eva,{PEOPLE}": person("eva", entryUUID="aaaa-2"), "uid=bob,ou=managers,dc=x": bob}
    assert comes(database, "bob") == account  # it was "email_conflict", and the nightly check deleted him
    assert known_as(database, account) == ("uid=bob,ou=managers,dc=x", "aaaa-1")


def test_the_nightly_check_finds_whom_it_knows_by_number(instance):
    database, _olivia = instance
    people = {f"uid={uid},{PEOPLE}": person(uid, entryUUID=f"aaaa-{uid}") for uid in ("ada", "bob", "eva")}
    directory = Directory(people)
    turn_on(database, directory)
    ids = {uid: comes(database, uid) for uid in ("ada", "bob", "eva")}
    with database.session() as db:  # ada last came before the numbers were kept
        db.get(User, ids["ada"]).directory_number = None
    directory.people = {f"uid=ada,{PEOPLE}": person("ada", entryUUID="aaaa-ada"),
                        "uid=bob,ou=managers,dc=x": person("bob", entryUUID="aaaa-bob")}
    asked = directory.connections
    report = check(database)
    assert (report.checked, report.deleted, report.disabled) == (3, 1, 0)
    assert directory.connections == asked + 2  # one for all of them, and one for eva's address
    assert known_as(database, ids["ada"])[1] == "aaaa-ada" and known_as(database, ids["eva"]) is None
    assert known_as(database, ids["bob"]) == ("uid=bob,ou=managers,dc=x", "aaaa-bob")


def test_somebody_moved_before_the_number_was_known_is_not_deleted(instance):
    database, _olivia = instance
    bob = person("bob")
    directory = Directory({f"uid=bob,{PEOPLE}": bob, f"uid=eva,{PEOPLE}": person("eva")})
    turn_on(database, directory)
    account = comes(database, "bob")
    comes(database, "eva")
    directory.people = {"uid=bob,ou=managers,dc=x": bob, f"uid=eva,{PEOPLE}": person("eva")}
    assert (check(database).deleted, check(database).left) == (0, "Bob") and known_as(database, account) is not None


def test_a_namesake_gets_an_account_of_their_own(instance):
    """Jan Novak left; a year later another Jan Novak starts at the same place, with his own number and address."""
    database, olivia = instance
    place = "cn=jan novak,ou=sales,dc=x"
    directory = Directory({place: person("jan", entryUUID="aaaa-1")})
    turn_on(database, directory)
    first = comes(database, "jan")
    with database.session() as db:
        finance = projects.create_team(db, db.get(User, olivia), name="Finance", color="#7db2ff", description="")
        db.add(ProjectMember(project_id=finance.id, user_id=first, role="owner"))
    directory.people = {place: person("jan2", entryUUID="aaaa-2")}
    second = comes(database, "jan2")
    assert isinstance(second, int) and second != first  # he was signed in as the first one, the owner of Finance
    assert known_as(database, second) == (place, "aaaa-2") and known_as(database, first) == ("#aaaa-1", "aaaa-1")
    directory.people["cn=jan novak,ou=board,dc=x"] = person("jan", entryUUID="aaaa-1")
    assert comes(database, "jan") == first  # back at another place


def of_1_2_2(database, account, days=30):
    """As 1.2.2 kept somebody who came last so many days ago: by the place in the directory, without the number."""
    with database.session() as db:
        user = db.get(User, account)
        user.directory_number, user.last_login_at = None, utcnow() - datetime.timedelta(days=days)


@pytest.mark.parametrize("at_night", [False, True])
def test_a_namesake_of_somebody_who_never_came_after_the_update(instance, at_night):
    """The account of whoever left before the update has no number: the new Jan Novak was signed in as the old one, and the
    nightly check wrote his number into the account by itself."""
    database, _olivia = instance
    place = "cn=jan novak,ou=sales,dc=x"
    directory = Directory({place: person("jan", entryUUID="aaaa-1"), "cn=eva,dc=x": person("eva", entryUUID="aaaa-3")})
    turn_on(database, directory)
    first, eva = comes(database, "jan"), comes(database, "eva")
    of_1_2_2(database, first)
    of_1_2_2(database, eva)
    directory.people = {  # eva's entry is older than her last coming, and her address is another by now
        place: person("jan2", entryUUID="aaaa-2", createTimestamp=(utcnow() - datetime.timedelta(days=2)).strftime("%Y%m%d%H%M%SZ")),
        "cn=eva,dc=x": person("eva", entryUUID="aaaa-3", mail="eva.married@example.com", createTimestamp="20200131120000Z")}
    if at_night:
        assert check(database) == directory_check.Report(checked=2, deleted=1, disabled=0)
        assert known_as(database, first) is None
    second = comes(database, "jan2")
    assert isinstance(second, int) and second != first and known_as(database, second) == (place, "aaaa-2")
    assert at_night or known_as(database, first) == (f"#account {first}", None)
    assert comes(database, "eva") == eva and known_as(database, eva) == ("cn=eva,dc=x", "aaaa-3")


def test_an_entry_made_anew_is_still_theirs(instance):
    """An entry deleted and added again, or a whole directory built again, has another number: everybody was locked out for
    good, and the nightly check deleted them."""
    database, _olivia = instance
    names = ("ada", "bob", "cyd", "eva")
    directory = Directory({f"uid={uid},{PEOPLE}": person(uid, entryUUID=f"aaaa-{uid}") for uid in names})
    turn_on(database, directory)
    ids = {uid: comes(database, uid) for uid in names}
    directory.people = {f"uid={uid},{PEOPLE}": person(uid, entryUUID=f"bbbb-{uid}") for uid in names if uid != "eva"}
    directory.people["uid=eva,ou=managers,dc=x"] = person("eva", entryUUID="bbbb-eva")  # at another place: the admins decide
    assert comes(database, "ada") == ids["ada"]
    assert check(database) == directory_check.Report(checked=4, deleted=0, disabled=0, left="Eva")
    assert [known_as(database, ids[uid])[1] for uid in names] == ["bbbb-ada", "bbbb-bob", "bbbb-cyd", "aaaa-eva"]
    assert {uid: comes(database, uid) for uid in ("ada", "bob", "cyd")} == {uid: ids[uid] for uid in ("ada", "bob", "cyd")}
    with database.session() as db:
        said = db.scalars(select(AuditEvent).where(AuditEvent.action == "user.new_entry_in_directory").order_by(AuditEvent.id)).all()
        assert [(one.target_id, one.details) for one in said] == [
            (str(ids[uid]), {"from": f"aaaa-{uid}", "to": f"bbbb-{uid}"}) for uid in ("ada", "bob", "cyd")]


def test_the_nightly_check_takes_nobody_s_entry_for_another_s(instance):
    """The older Jan left before his number was known, the younger one moved to his place: one entry for both, and the check
    failed every night at the unique key."""
    database, _olivia = instance
    sales, it = "cn=jan novak,ou=sales,dc=x", "cn=jan novak,ou=it,dc=x"
    younger, others = person("jan2", entryUUID="aaaa-2"), {f"uid={uid},{PEOPLE}": person(uid) for uid in ("ada", "eva")}
    directory = Directory({sales: person("jan"), it: younger, **others})
    turn_on(database, directory)
    older, second, _ada, _eva = (comes(database, uid) for uid in ("jan", "jan2", "ada", "eva"))
    directory.people = {sales: younger, **others}
    assert check(database) == directory_check.Report(checked=4, deleted=1, disabled=0)
    assert known_as(database, older) is None and known_as(database, second) == (sales, "aaaa-2")


def test_two_who_change_places_keep_their_accounts(instance):
    database, _olivia = instance
    ada, bob = person("ada", entryUUID="aaaa-1"), person("bob", entryUUID="aaaa-2")
    directory = Directory({"cn=1,dc=x": ada, "cn=2,dc=x": bob})
    turn_on(database, directory)
    accounts = comes(database, "ada"), comes(database, "bob")
    directory.people = {"cn=1,dc=x": bob, "cn=2,dc=x": ada}
    assert (comes(database, "ada"), comes(database, "bob")) == accounts
    assert [known_as(database, one)[0] for one in accounts] == ["cn=2,dc=x", "cn=1,dc=x"]


# --- who left, and what others use of theirs ------------------------------------------------------------------------------------------

def test_somebody_whose_credential_others_use_is_not_deleted(instance, monkeypatch):
    """It went to the trash with their empty project, and a month later the others' runs failed."""
    database, olivia = instance
    directory = Directory({f"uid={uid},{PEOPLE}": person(uid) for uid in ("ada", "bob", "eva")})
    turn_on(database, directory)
    ids = {uid: comes(database, uid) for uid in ("ada", "bob", "eva")}
    with database.session() as db:
        bob, home = db.get(User, ids["bob"]), db.scalar(select(Project).where(Project.owner_user_id == ids["bob"]))
        made = service.create(db, bob, BOX, project_id=home.id, name="ERP", type="bearer", production={"token": "t"},
                              production_hosts="erp.example.com")
        credential = made.id
        assert access.lent_by(db, ids["bob"]) == []  # only his own yet
        sharing.share(db, bob, credential, user_id=ids["ada"], role="user")
        assert access.lent_by(db, ids["bob"]) == ["ERP"]
    del directory.people[f"uid=bob,{PEOPLE}"]
    report = check(database)
    assert (report.deleted, report.disabled) == (0, 1)
    with database.session() as db:  # and deleted by hand: the project stays with the credential
        from flowyard import users_admin

        users_admin.delete(db, db.get(User, olivia), ids["bob"])
        assert db.get(Project, home.id).deleted_at is None
    monkeypatch.setattr(trash, "utcnow", lambda: utcnow() + datetime.timedelta(days=60))
    assert trash.empty(database, None, BOX) == (0, [])
    with database.session() as db:
        assert access.run_may_use(db, db.get(User, ids["ada"]), db.get(Credential, credential))


# --- group admins ------------------------------------------------------------------------------------------------------------------------

def test_a_group_admin_reads_no_addresses_and_no_disabled_accounts(database):
    with database.session() as db:
        olivia, mia, tina, otto = (add_user(db, name, role) for name, role in (
            ("Olivia", "admin"), ("Mia", "member"), ("Tina", "member"), ("Otto", "member")))
        tina.disabled = True
        group = groups.create(db, olivia, name="Ops", description="", may_have_api_keys=False).id
        db.add(GroupMember(group_id=group, user_id=mia.id, is_admin=True))
    with database.session() as db:
        mia, olivia = db.merge(mia), db.merge(olivia)
        with pytest.raises(Invalid):
            groups.add_member(db, mia, group, tina.id)
        assert groups.add_member(db, mia, group, otto.id).email is None
        assert {row.email for row in groups.members(db, mia, group)} == {None}
        assert groups.add_member(db, olivia, group, tina.id).email == tina.email
        assert {row.email for row in groups.members(db, olivia, group)} == {mia.email, otto.email, tina.email}
        groups.remove_member(db, mia, group, tina.id)  # she sees her in the list, and may take her out


# --- names in one form ------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("written", "one"), [
    ("CN=Smith\\2C John, OU=People,DC=x", "cn=smith\\, john,ou=people,dc=x"),
    ("cn=smith\\, john,ou=people,dc=x", "cn=smith\\, john,ou=people,dc=x"),
    ("cn=C# Developers,dc=x", "cn=c\\# developers,dc=x"),
    ("cn=a=b,dc=x", "cn=a\\=b,dc=x"),
    ("uid=b + cn=a,dc=x", "cn=a+uid=b,dc=x"),
    ("cn=\\C4\\8Capek ,dc=x", "cn=čapek,dc=x"),
    ("cn=end\\ ,dc=x", "cn=end\\ ,dc=x"),
    ("cn=\\FF\\FE,dc=x", "cn=\\ff\\fe,dc=x"),
    ("cn=nul\\00,dc=x", "cn=nul\\00,dc=x")])
def test_a_name_has_one_form(written, one):
    assert dn.normalize(written) == dn.normalize(one) == one


@pytest.mark.parametrize("written", ["", " ", "x", "cn", "cn=", "cn=a,", "cn=a,,dc=x", "=x", "cn=a\\", "c n=a", "#5"])
def test_what_is_no_name(written):
    with pytest.raises(ValueError):
        dn.normalize(written)


def test_a_group_with_a_comma_is_mapped_however_the_directory_writes_it(instance):
    database, _olivia = instance
    member = f"uid=ada,{PEOPLE}"
    directory = Directory({member: person("ada")}, {"CN=Sales\\2C EMEA,DC=x": [member]})
    turn_on(database, directory)
    with database.session() as db:
        group = groups.create(db, db.scalar(select(User)), name="Sales", description="", may_have_api_keys=False).id
        sign_in.save_ldap(db, sign_in.SystemActor(), {"group_filter": "(member={dn})", "mappings": [
            {"group": "cn=Sales\\, EMEA,dc=x", "group_id": group}]}, box=BOX, ip=None)
    account = comes(database, "ada")
    with database.session() as db:
        assert db.scalars(select(GroupMember.group_id).where(GroupMember.user_id == account)).all() == [group]


# --- certificates -----------------------------------------------------------------------------------------------------------------------------

@pytest.fixture
def certificate(tmp_path, monkeypatch):
    """A certificate of an authority only this server knows, for the address 127.0.0.1."""
    key, name = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test")])
    now = datetime.datetime.now(datetime.UTC)
    made = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - datetime.timedelta(hours=1))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    pem = tmp_path / "cert.pem"
    pem.write_bytes(made.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    monkeypatch.setenv("SSL_CERT_FILE", str(pem))
    oidc._trusted.cache_clear()
    yield context
    oidc._trusted.cache_clear()


def test_ldaps_takes_a_certificate_for_an_address(instance, certificate, monkeypatch):
    """ldap3's own check knows names only, so the way in was to turn the check off."""
    database, _olivia = instance
    directory = Directory({f"uid=ada,{PEOPLE}": person("ada")}, tls=certificate)
    with database.session() as db:
        sign_in.save_ldap(db, sign_in.SystemActor(), {
            "enabled": True, "server_url": directory.url, "security": "ldaps", "bind_dn": "cn=flowyard,dc=x",
            "bind_password": "service-password", "base_dn": "dc=x"}, box=BOX, ip=None)
    assert isinstance(comes(database, "ada"), int)
    monkeypatch.delenv("SSL_CERT_FILE")
    assert comes(database, "ada") == "Unavailable"


def test_a_provider_behind_the_company_s_own_authority_is_asked(certificate):
    listening = socket.create_server(("127.0.0.1", 0))

    def serve():
        with certificate.wrap_socket(listening.accept()[0], server_side=True) as connection:
            connection.recv(4096)
            connection.sendall(b"HTTP/1.1 200 OK\r\ncontent-length: 14\r\n\r\n{\"issuer\":\"x\"}")

    threading.Thread(target=serve, daemon=True).start()
    assert oidc.issuer_at(f"https://127.0.0.1:{listening.getsockname()[1]}/realm") == "x"
    listening.close()


def test_the_audit_says_who_moved(instance):
    database, _olivia = instance
    bob = person("bob", entryUUID="aaaa-1")
    directory = Directory({"cn=1,dc=x": bob})
    turn_on(database, directory)
    account = comes(database, "bob")
    directory.people = {"cn=2,dc=x": bob}
    comes(database, "bob")
    with database.session() as db:
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "user.moved_in_directory"))
        assert (event.target_id, event.details) == (str(account), {"from": "cn=1,dc=x", "to": "cn=2,dc=x"})
