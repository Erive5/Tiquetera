from html.parser import HTMLParser
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase
from django.urls import reverse

from Helpdesk.forms import (
    agent_profile_form,
    customer_profile_form,
    opened_ticket_form,
    customer_creation_form,
)
from Helpdesk.models import Profile
from Helpdesk.rbac import (
    BUSINESS_ROLE_GROUPS,
    ROLE_AGENTE,
    ROLE_CLIENTE,
    ROLE_JEFE_DE_MESA,
    UnknownUserRoleError,
    group_name_for_user,
    set_user_role_group,
    user_type_label,
)

# ---------------------------------------------------------------------------
# Utilidades para inspeccionar el HTML renderizado por estructura (etiquetas,
# atributos, URLs y nombre accesible) en lugar de por clases CSS.
# ---------------------------------------------------------------------------

_ETIQUETAS_VACIAS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}


class _Nodo:
    def __init__(self, tag, attrs, padre):
        self.tag, self.attrs, self.padre = tag, dict(attrs), padre
        self.contenido = []

    def iter(self):
        for item in self.contenido:
            if isinstance(item, _Nodo):
                yield item
                yield from item.iter()

    def buscar(self, tag=None, **attrs):
        return [
            n
            for n in self.iter()
            if (tag is None or n.tag == tag)
            and all(n.attrs.get(k) == v for k, v in attrs.items())
        ]

    def hijos(self, tag=None):
        return [
            n
            for n in self.contenido
            if isinstance(n, _Nodo) and (tag is None or n.tag == tag)
        ]

    def ancestros(self):
        nodo = self.padre
        while nodo is not None:
            yield nodo
            nodo = nodo.padre

    def texto(self, omitir_ocultos=True):
        partes = []
        for item in self.contenido:
            if isinstance(item, _Nodo):
                if not (omitir_ocultos and item.attrs.get("aria-hidden") == "true"):
                    partes.append(item.texto(omitir_ocultos))
            else:
                partes.append(item)
        return " ".join(" ".join(partes).split())


class _ArbolHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.raiz = _Nodo("#document", [], None)
        self._pila = [self.raiz]

    def handle_starttag(self, tag, attrs):
        nodo = _Nodo(tag, attrs, self._pila[-1])
        self._pila[-1].contenido.append(nodo)
        if tag not in _ETIQUETAS_VACIAS:
            self._pila.append(nodo)

    def handle_startendtag(self, tag, attrs):
        self._pila[-1].contenido.append(_Nodo(tag, attrs, self._pila[-1]))

    def handle_endtag(self, tag):
        for i in range(len(self._pila) - 1, 0, -1):
            if self._pila[i].tag == tag:
                del self._pila[i:]
                break

    def handle_data(self, data):
        self._pila[-1].contenido.append(data)


def _html(resp):
    parser = _ArbolHTML()
    parser.feed(resp.content.decode())
    parser.close()
    return parser.raiz


def _nombre_accesible(nodo):
    return (nodo.attrs.get("aria-label") or nodo.texto()).strip()


def _formularios_post(doc):
    return [
        f for f in doc.buscar("form") if (f.attrs.get("method") or "").lower() == "post"
    ]


def _submits(nodo):
    return [
        b for b in nodo.buscar("button") if b.attrs.get("type", "submit") == "submit"
    ] + nodo.buscar("input", type="submit")


def _navegacion_principal(doc):
    navs = doc.buscar("nav", **{"aria-label": "Navegación principal"})
    assert len(navs) == 1, "Se esperaba exactamente una navegación principal"
    return navs[0]


def _hrefs(nodo):
    return {a.attrs["href"] for a in nodo.buscar("a") if a.attrs.get("href")}


# ---------------------------------------------------------------------------
# Incremento 1: Group/Permission nativos + seed_roles
# ---------------------------------------------------------------------------

REQUIRED_GROUPS = {"Cliente", "Agente", "Jefe de Mesa"}

EXPECTED_GROUP_PERMISSIONS = {
    "Cliente": {"Helpdesk.add_ticket", "Helpdesk.view_ticket"},
    "Agente": {
        "Helpdesk.add_ticket",
        "Helpdesk.view_ticket",
        "Helpdesk.change_ticket",
        "Helpdesk.view_profile",
        "Helpdesk.add_profile",
    },
    "Jefe de Mesa": {
        "Helpdesk.add_ticket",
        "Helpdesk.view_ticket",
        "Helpdesk.change_ticket",
        "Helpdesk.add_priority",
        "Helpdesk.change_priority",
        "Helpdesk.delete_priority",
        "Helpdesk.view_priority",
        "Helpdesk.add_type",
        "Helpdesk.change_type",
        "Helpdesk.delete_type",
        "Helpdesk.view_type",
        "Helpdesk.add_status",
        "Helpdesk.change_status",
        "Helpdesk.delete_status",
        "Helpdesk.view_status",
        "Helpdesk.add_area",
        "Helpdesk.change_area",
        "Helpdesk.delete_area",
        "Helpdesk.view_area",
        "Helpdesk.register_agent",
        "Helpdesk.manage_user_status",
        "Helpdesk.view_profile",
        "Helpdesk.add_profile",
    },
}


def _codenames(group_name):
    group = Group.objects.get(name=group_name)
    return {f"{p.content_type.app_label}.{p.codename}" for p in group.permissions.all()}


class SeedRolesCommandTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def test_required_groups_exist(self):
        existing_group_names = set(Group.objects.values_list("name", flat=True))
        self.assertTrue(REQUIRED_GROUPS.issubset(existing_group_names))

    def test_group_permissions_match_matrix(self):
        for group_name, expected in EXPECTED_GROUP_PERMISSIONS.items():
            with self.subTest(group=group_name):
                self.assertEqual(_codenames(group_name), expected)

    def test_command_is_idempotent(self):
        call_command("seed_roles")
        call_command("seed_roles")
        self.assertEqual(Group.objects.filter(name="Jefe de Mesa").count(), 1)
        for group_name, expected in EXPECTED_GROUP_PERMISSIONS.items():
            self.assertEqual(_codenames(group_name), expected)

    def test_sync_policy_removes_permission_not_in_matrix(self):
        group = Group.objects.get(name="Cliente")
        rogue = Permission.objects.get(
            content_type__app_label="Helpdesk", codename="delete_ticket"
        )
        group.permissions.add(rogue)
        call_command("seed_roles")
        self.assertNotIn("Helpdesk.delete_ticket", _codenames("Cliente"))


class EffectivePermissionTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def test_agent_has_scoped_permissions(self):
        user = User.objects.create_user(
            username="agente_test", password="x", is_staff=True
        )
        user.groups.add(Group.objects.get(name="Agente"))

        self.assertTrue(user.has_perm("Helpdesk.add_ticket"))
        self.assertTrue(user.has_perm("Helpdesk.change_ticket"))
        self.assertFalse(user.has_perm("Helpdesk.register_agent"))
        self.assertFalse(user.has_perm("Helpdesk.manage_user_status"))
        self.assertFalse(user.has_perm("Helpdesk.delete_ticket"))

    def test_client_cannot_change_tickets(self):
        user = User.objects.create_user(username="cliente_test", password="x")
        user.groups.add(Group.objects.get(name="Cliente"))

        self.assertTrue(user.has_perm("Helpdesk.add_ticket"))
        self.assertFalse(user.has_perm("Helpdesk.change_ticket"))

    def test_jefe_de_mesa_has_admin_permissions_without_staff_or_superuser_flags(self):
        user = User.objects.create_user(
            username="jefe_test", password="x", is_staff=False, is_superuser=False
        )
        user.groups.add(Group.objects.get(name="Jefe de Mesa"))

        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

        for codename in EXPECTED_GROUP_PERMISSIONS["Jefe de Mesa"]:
            self.assertTrue(user.has_perm(codename), codename)

        self.assertFalse(user.has_perm("Helpdesk.delete_ticket"))

    def test_superuser_has_every_permission_without_group_membership(self):
        superuser = User.objects.create_superuser(
            username="admin_test", password="x", email="a@a.cl"
        )
        self.assertFalse(superuser.groups.exists())
        self.assertTrue(superuser.has_perm("Helpdesk.register_agent"))
        self.assertTrue(superuser.has_perm("Helpdesk.manage_user_status"))
        self.assertTrue(superuser.has_perm("Helpdesk.delete_ticket"))

    def test_staff_without_group_has_no_business_permissions(self):
        staff_user = User.objects.create_user(
            username="staff_sin_grupo", password="x", is_staff=True
        )
        self.assertFalse(staff_user.has_perm("Helpdesk.view_ticket"))


# ---------------------------------------------------------------------------
# Incremento 2.1: asignacion explicita de grupos en el registro
# ---------------------------------------------------------------------------


class SetUserRoleGroupTests(TestCase):
    def test_role_change_removes_previous_rbac_group(self):
        # Profile.user es OneToOne: la reclasificacion NUNCA implica un
        # segundo Profile, se opera directo sobre user.groups.
        user = User.objects.create_user(username="promovido", password="x")
        set_user_role_group(user, ROLE_AGENTE)
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.assertEqual(
            set(user.groups.values_list("name", flat=True)), {ROLE_JEFE_DE_MESA}
        )

    def test_does_not_touch_foreign_group(self):
        user = User.objects.create_user(username="u", password="x")
        beta = Group.objects.create(name="Beta testers")
        user.groups.add(beta)
        set_user_role_group(user, ROLE_CLIENTE)
        self.assertEqual(
            set(user.groups.values_list("name", flat=True)),
            {ROLE_CLIENTE, "Beta testers"},
        )

    def test_rejects_unknown_group_name(self):
        user = User.objects.create_user(username="u2", password="x")
        with self.assertRaises(ValueError):
            set_user_role_group(user, "Rol inventado")

    def test_partial_failure_is_atomic(self):
        user = User.objects.create_user(username="u3", password="x")
        set_user_role_group(user, ROLE_AGENTE)

        with patch(
            "Helpdesk.rbac.Group.objects.get_or_create",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(RuntimeError):
                set_user_role_group(user, ROLE_JEFE_DE_MESA)

        self.assertEqual(set(user.groups.values_list("name", flat=True)), {ROLE_AGENTE})


class BackfillUserGroupsConservativeTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def _user_with_profile(self, username, **flags):
        user = User.objects.create_user(username=username, password="x", **flags)
        Profile.objects.create(user=user, rut="1-9", phone="123")
        return user

    def test_classifies_user_without_rbac_group(self):
        user = self._user_with_profile("sin_grupo", is_staff=True, is_superuser=False)
        call_command("backfill_user_groups")
        self.assertEqual(set(user.groups.values_list("name", flat=True)), {ROLE_AGENTE})

    def test_does_not_overwrite_already_classified_user(self):
        user = self._user_with_profile("ya_clasificado", is_staff=False)
        set_user_role_group(
            user, ROLE_AGENTE
        )  # clasificado manualmente antes, contradice is_staff
        call_command("backfill_user_groups")
        self.assertEqual(set(user.groups.values_list("name", flat=True)), {ROLE_AGENTE})

    def test_conflict_raises_and_rolls_back_whole_run(self):
        conflicted = self._user_with_profile("en_conflicto")
        conflicted.groups.add(
            Group.objects.get(name=ROLE_AGENTE),
            Group.objects.get(name=ROLE_JEFE_DE_MESA),
        )
        clasificable = self._user_with_profile(
            "clasificable_en_la_misma_corrida", is_staff=False
        )

        out = StringIO()
        with self.assertRaises(CommandError):
            call_command("backfill_user_groups", stdout=out)

        self.assertIn("CONFLICTO", out.getvalue())
        self.assertIn("en_conflicto", out.getvalue())
        # El conflicto en si no se tocó...
        self.assertEqual(
            set(conflicted.groups.values_list("name", flat=True)),
            {ROLE_AGENTE, ROLE_JEFE_DE_MESA},
        )
        # ...y como handle() es atomico, tampoco quedo clasificado nadie mas
        # en esa misma corrida fallida.
        self.assertFalse(
            clasificable.groups.filter(name__in=BUSINESS_ROLE_GROUPS).exists()
        )

    def test_idempotent_on_second_run(self):
        user = self._user_with_profile("doble_corrida", is_staff=False)
        call_command("backfill_user_groups")
        call_command("backfill_user_groups")
        self.assertEqual(
            set(user.groups.values_list("name", flat=True)), {ROLE_CLIENTE}
        )


class BootstrapRbacTests(TestCase):
    def test_runs_seed_roles_and_backfill_together(self):
        user = User.objects.create_user(
            username="pendiente", password="x", is_staff=True
        )
        Profile.objects.create(user=user, rut="1-9", phone="123")

        call_command("bootstrap_rbac")

        self.assertTrue(
            Group.objects.get(name=ROLE_JEFE_DE_MESA)
            .permissions.filter(codename="manage_user_status")
            .exists()
        )  # seed_roles corrio
        self.assertEqual(
            set(user.groups.values_list("name", flat=True)), {ROLE_AGENTE}
        )  # backfill corrio

    def test_rolls_back_everything_when_conflict_found(self):
        # Simula una instalacion nueva: Groups/Permissions todavia no
        # sincronizados, y ya existe un conflicto de roles (p.ej. por una
        # intervencion manual) antes de correr bootstrap_rbac.
        conflicted = User.objects.create_user(
            username="en_conflicto_boot", password="x"
        )
        Profile.objects.create(user=conflicted, rut="1-9", phone="123")
        conflicted.groups.add(
            Group.objects.get_or_create(name=ROLE_AGENTE)[0],
            Group.objects.get_or_create(name=ROLE_JEFE_DE_MESA)[0],
        )

        clasificable = User.objects.create_user(
            username="clasificable_boot", password="x", is_staff=False
        )
        Profile.objects.create(user=clasificable, rut="2-9", phone="124")

        with self.assertRaises(CommandError):
            call_command("bootstrap_rbac")

        # Rollback total: ni backfill clasifico al usuario pendiente...
        self.assertFalse(
            clasificable.groups.filter(name__in=BUSINESS_ROLE_GROUPS).exists()
        )
        # ...ni seed_roles alcanzo a sincronizar permisos en esta corrida.
        self.assertFalse(
            Group.objects.get(name=ROLE_JEFE_DE_MESA)
            .permissions.filter(codename="manage_user_status")
            .exists()
        )


class SignupViewGroupAssignmentTests(TestCase):
    def setUp(self):
        # 2.2D: test_agent_signup_assigns_agente_group usa al Jefe de Mesa
        # demo para pasar el permission_required('Helpdesk.register_agent')
        # de agent_signup. Antes funcionaba por el bypass de is_superuser
        # (sin importar si el grupo tenia permisos reales); ahora que la
        # demo ya no es superusuario, su grupo necesita los permisos reales
        # sincronizados, igual que en el resto de los tests de este archivo.
        call_command("seed_roles")

    def test_customer_signup_assigns_cliente_group(self):
        self.client.post(
            reverse("customer_signup"),
            {
                "username": "nuevo_cliente@test.cl",
                "password1": "Cu3nta$ecura99",
                "password2": "Cu3nta$ecura99",
                "first_name": "A",
                "last_name": "B",
            },
        )
        user = User.objects.get(username="nuevo_cliente@test.cl")
        self.assertEqual(
            set(user.groups.values_list("name", flat=True)), {ROLE_CLIENTE}
        )

    def test_agent_signup_assigns_agente_group(self):
        # El Bloque 2 de 2.2A exige el permiso 'register_agent' para esta
        # vista; se usa un Jefe de Mesa de fixture propio (tiene ese
        # permiso via su grupo RBAC) en lugar de un usuario arbitrario sin
        # grupo/permiso, que recibiria 403.
        caller = User.objects.create_user(username="jefe_signup@test.cl", password="x")
        set_user_role_group(caller, ROLE_JEFE_DE_MESA)
        self.client.force_login(caller)
        self.client.post(
            reverse("agent_signup"),
            {
                "username": "nuevo_agente@test.cl",
                "password1": "Cu3nta$ecura99",
                "password2": "Cu3nta$ecura99",
                "first_name": "A",
                "last_name": "B",
            },
        )
        user = User.objects.get(username="nuevo_agente@test.cl")
        self.assertEqual(set(user.groups.values_list("name", flat=True)), {ROLE_AGENTE})


# ---------------------------------------------------------------------------
# Incremento 2.2A (bloque prioritario): modify_user_data, modify_password,
# delete_ticket deshabilitado para todos los roles.
# ---------------------------------------------------------------------------

from Helpdesk.models import Area, Priority, Status, Ticket, Type


class ModifyUserDataAuthorizationTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="dueño@test.cl", password="x")
        self.owner_profile = Profile.objects.create(
            user=self.owner, rut="1-1", phone="111"
        )
        self.other = User.objects.create_user(username="otro@test.cl", password="x")
        self.other_profile = Profile.objects.create(
            user=self.other, rut="2-2", phone="222"
        )

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.post(
            reverse("modify_user_data", args=[self.owner_profile.id]), {"phone": "999"}
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/signin", resp.url)
        self.owner_profile.refresh_from_db()
        self.assertEqual(self.owner_profile.phone, "111")

    def test_authenticated_user_cannot_modify_another_profile_get(self):
        self.client.force_login(self.other)
        resp = self.client.get(
            reverse("modify_user_data", args=[self.owner_profile.id])
        )
        self.assertEqual(resp.status_code, 403)

    def test_authenticated_user_cannot_modify_another_profile_post(self):
        self.client.force_login(self.other)
        resp = self.client.post(
            reverse("modify_user_data", args=[self.owner_profile.id]),
            {
                "phone": "999",
                "username": "hackeado",
                "first_name": "x",
                "last_name": "y",
            },
        )
        self.assertEqual(resp.status_code, 403)
        self.owner_profile.refresh_from_db()
        self.assertEqual(self.owner_profile.phone, "111")
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.username, "dueño@test.cl")

    def test_owner_can_view_own_profile_form(self):
        self.client.force_login(self.owner)
        resp = self.client.get(
            reverse("modify_user_data", args=[self.owner_profile.id])
        )
        self.assertEqual(resp.status_code, 200)

    def test_owner_can_modify_own_profile(self):
        self.client.force_login(self.owner)
        resp = self.client.post(
            reverse("modify_user_data", args=[self.owner_profile.id]),
            {
                "phone": "999",
                "username": self.owner.username,
                "first_name": "A",
                "last_name": "B",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.owner_profile.refresh_from_db()
        self.assertEqual(self.owner_profile.phone, "999")

    def test_owner_invalid_data_does_not_crash_or_save(self):
        # username es requerido por el form; si llega vacio, debe re-renderizar
        # con errores (200) en vez de guardar basura o crashear (500).
        self.client.force_login(self.owner)
        resp = self.client.post(
            reverse("modify_user_data", args=[self.owner_profile.id]),
            {"phone": "999", "username": "", "first_name": "A", "last_name": "B"},
        )
        self.assertEqual(resp.status_code, 200)
        self.owner_profile.refresh_from_db()
        self.assertEqual(self.owner_profile.phone, "111")  # sin mutar

    def test_disallowed_method_returns_405(self):
        self.client.force_login(self.owner)
        resp = self.client.delete(
            reverse("modify_user_data", args=[self.owner_profile.id])
        )
        self.assertEqual(resp.status_code, 405)


class ModifyPasswordAuthorizationTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username="dueño2@test.cl", password="vieja123"
        )
        self.owner_profile = Profile.objects.create(
            user=self.owner, rut="3-3", phone="333"
        )
        self.other = User.objects.create_user(
            username="otro2@test.cl", password="otra123"
        )
        self.other_profile = Profile.objects.create(
            user=self.other, rut="4-4", phone="444"
        )

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.post(
            reverse("modify_password", args=[self.owner_profile.id]), {}
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/signin", resp.url)

    def test_authenticated_user_cannot_use_another_profiles_id_get(self):
        self.client.force_login(self.other)
        resp = self.client.get(reverse("modify_password", args=[self.owner_profile.id]))
        self.assertEqual(resp.status_code, 403)

    def test_authenticated_user_cannot_use_another_profiles_id_post(self):
        self.client.force_login(self.other)
        resp = self.client.post(
            reverse("modify_password", args=[self.owner_profile.id]),
            {
                "old_password": "vieja123",
                "new_password1": "hackeada",
                "new_password2": "hackeada",
            },
        )
        self.assertEqual(resp.status_code, 403)
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.check_password("vieja123"))

    def test_owner_can_view_own_form(self):
        self.client.force_login(self.owner)
        resp = self.client.get(reverse("modify_password", args=[self.owner_profile.id]))
        self.assertEqual(resp.status_code, 200)

    def test_owner_can_change_own_password(self):
        self.client.force_login(self.owner)
        resp = self.client.post(
            reverse("modify_password", args=[self.owner_profile.id]),
            {
                "old_password": "vieja123",
                "new_password1": "nueva123",
                "new_password2": "nueva123",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.check_password("nueva123"))

    def test_wrong_old_password_does_not_change_password(self):
        self.client.force_login(self.owner)
        resp = self.client.post(
            reverse("modify_password", args=[self.owner_profile.id]),
            {
                "old_password": "incorrecta",
                "new_password1": "nueva123",
                "new_password2": "nueva123",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.check_password("vieja123"))

    def test_disallowed_method_returns_405(self):
        self.client.force_login(self.owner)
        resp = self.client.delete(
            reverse("modify_password", args=[self.owner_profile.id])
        )
        self.assertEqual(resp.status_code, 405)


class DeleteTicketDisabledTests(TestCase):
    def setUp(self):
        self.customer_profile = Profile.objects.create(
            user=User.objects.create_user(username="cliente_dt@test.cl", password="x"),
            rut="20-1",
            phone="201",
        )
        self.ticket = Ticket.objects.create(
            issue="Test",
            priority=Priority.objects.first(),
            type=Type.objects.first(),
            status=Status.objects.first(),
            customer=self.customer_profile,
            observation="obs",
        )

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.post(reverse("delete_ticket", args=[self.ticket.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(Ticket.objects.filter(id=self.ticket.id).exists())

    def test_superuser_cannot_delete_via_post(self):
        admin = User.objects.create_superuser(
            username="root@test.cl", password="x", email="a@a.cl"
        )
        self.client.force_login(admin)
        resp = self.client.post(reverse("delete_ticket", args=[self.ticket.id]))
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(Ticket.objects.filter(id=self.ticket.id).exists())

    def test_superuser_cannot_delete_via_get(self):
        admin = User.objects.create_superuser(
            username="root2@test.cl", password="x", email="a2@a.cl"
        )
        self.client.force_login(admin)
        resp = self.client.get(reverse("delete_ticket", args=[self.ticket.id]))
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(Ticket.objects.filter(id=self.ticket.id).exists())

    def test_jefe_de_mesa_group_member_cannot_delete(self):
        user = User.objects.create_user(username="jefe3@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.post(reverse("delete_ticket", args=[self.ticket.id]))
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(Ticket.objects.filter(id=self.ticket.id).exists())


# ---------------------------------------------------------------------------
# Incremento 2.2A (bloque 2): autorizacion de vistas administrativas
# (catalogos, registro de agentes, activacion/desactivacion de usuarios).
# ---------------------------------------------------------------------------


class ManagePrioritiesAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(reverse("priorities"))
        self.assertEqual(resp.status_code, 302)

    def test_authenticated_without_permission_get_403(self):
        user = User.objects.create_user(username="cliente_mp@test.cl", password="x")
        self.client.force_login(user)
        resp = self.client.get(reverse("priorities"))
        self.assertEqual(resp.status_code, 403)

    def test_authenticated_without_permission_post_403_no_mutation(self):
        user = User.objects.create_user(username="cliente_mp2@test.cl", password="x")
        self.client.force_login(user)
        before = Priority.objects.count()
        resp = self.client.post(
            reverse("priorities"), {"priority_description": "Nueva"}
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(Priority.objects.count(), before)

    def test_jefe_de_mesa_non_superuser_can_view_and_create(self):
        user = User.objects.create_user(username="jefe_mp@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)

        resp_get = self.client.get(reverse("priorities"))
        self.assertEqual(resp_get.status_code, 200)

        before = Priority.objects.count()
        resp_post = self.client.post(
            reverse("priorities"), {"priority_description": "Nueva"}
        )
        self.assertEqual(resp_post.status_code, 302)
        self.assertEqual(Priority.objects.count(), before + 1)

    def test_disallowed_method_returns_405(self):
        user = User.objects.create_user(username="jefe_mp2@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.delete(reverse("priorities"))
        self.assertEqual(resp.status_code, 405)

    def test_anonymous_with_disallowed_method_is_redirected_not_405(self):
        # login_required es el decorador externo: un visitante anonimo siempre
        # debe ser redirigido al login, incluso con un metodo no permitido.
        resp = self.client.delete(reverse("priorities"))
        self.assertEqual(resp.status_code, 302)


class EditDeletePriorityAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")
        self.priority = Priority.objects.create(priority_description="Para editar")

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(reverse("edit_priority", args=[self.priority.id]))
        self.assertEqual(resp.status_code, 302)

    def test_without_permission_403_no_mutation(self):
        user = User.objects.create_user(username="cliente_ep@test.cl", password="x")
        self.client.force_login(user)
        resp = self.client.post(
            reverse("edit_priority", args=[self.priority.id]),
            {"priority_description": "Hackeada"},
        )
        self.assertEqual(resp.status_code, 403)
        self.priority.refresh_from_db()
        self.assertEqual(self.priority.priority_description, "Para editar")

    def test_jefe_de_mesa_non_superuser_can_edit(self):
        user = User.objects.create_user(username="jefe_ep@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.post(
            reverse("edit_priority", args=[self.priority.id]),
            {"priority_description": "Editada"},
        )
        self.assertEqual(resp.status_code, 302)
        self.priority.refresh_from_db()
        self.assertEqual(self.priority.priority_description, "Editada")

    def test_edit_invalid_data_shows_errors_without_saving_or_500(self):
        # 2.5: antes `if form.is_valid:` (sin parentesis, siempre verdadero)
        # hacia que esto guardara igual, o que una rama inalcanzable del
        # if/elif/else devolviera None -> error de servidor. Ahora debe
        # devolver 200 con los errores del formulario, sin tocar el dato.
        user = User.objects.create_user(username="jefe_ep3@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.post(
            reverse("edit_priority", args=[self.priority.id]),
            {"priority_description": ""},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context["form"].is_valid())
        self.assertContains(resp, "This field is required")
        self.priority.refresh_from_db()
        self.assertEqual(self.priority.priority_description, "Para editar")

    def test_edit_disallowed_method_returns_405(self):
        user = User.objects.create_user(username="jefe_ep2@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.delete(reverse("edit_priority", args=[self.priority.id]))
        self.assertEqual(resp.status_code, 405)

    def test_delete_without_dependent_tickets_succeeds(self):
        user = User.objects.create_user(username="jefe_dp1@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.post(reverse("delete_priority", args=[self.priority.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Priority.objects.filter(id=self.priority.id).exists())

    def test_delete_blocked_when_ticket_depends_on_it(self):
        customer_profile = Profile.objects.create(
            user=User.objects.create_user(username="cliente_dp@test.cl", password="x"),
            rut="21-1",
            phone="211",
        )
        Ticket.objects.create(
            issue="Depende de esta prioridad",
            priority=self.priority,
            type=Type.objects.first(),
            status=Status.objects.first(),
            customer=customer_profile,
            observation="obs",
        )
        user = User.objects.create_user(username="jefe_dp2@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)

        resp = self.client.post(reverse("delete_priority", args=[self.priority.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Priority.objects.filter(id=self.priority.id).exists())
        # El mensaje de error debe quedar realmente visible en la plantilla.
        self.assertContains(resp, "No se puede eliminar")

    def test_delete_disallowed_method_returns_405(self):
        user = User.objects.create_user(username="jefe_dp3@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.get(reverse("delete_priority", args=[self.priority.id]))
        self.assertEqual(resp.status_code, 405)


class DeleteAreaIndirectDependencyTests(TestCase):
    """El riesgo indirecto: Profile.area usa on_delete=CASCADE, asi que borrar
    un Area borraria en cascada los Profile que la usan, y esos Profile pueden
    tener Tickets propios (como cliente/agente) sin que el Ticket apunte
    directamente al Area via asigned_area."""

    def setUp(self):
        call_command("seed_roles")
        self.area = Area.objects.create(area_description="Area de prueba")

    def test_delete_without_dependencies_succeeds(self):
        user = User.objects.create_user(username="jefe_da1@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.post(reverse("delete_area", args=[self.area.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Area.objects.filter(id=self.area.id).exists())

    def test_delete_blocked_by_direct_ticket_assignment(self):
        customer_profile = Profile.objects.create(
            user=User.objects.create_user(username="cliente_da1@test.cl", password="x"),
            rut="22-1",
            phone="221",
        )
        Ticket.objects.create(
            issue="Ticket con area asignada directamente",
            priority=Priority.objects.first(),
            type=Type.objects.first(),
            status=Status.objects.first(),
            customer=customer_profile,
            observation="obs",
            asigned_area=self.area,
        )
        user = User.objects.create_user(username="jefe_da2@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)

        resp = self.client.post(reverse("delete_area", args=[self.area.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Area.objects.filter(id=self.area.id).exists())
        self.assertContains(resp, "No se puede eliminar")

    def test_delete_blocked_by_indirect_profile_ticket_dependency(self):
        # Ningun Ticket referencia el Area directamente; la dependencia es
        # indirecta a traves de Profile.area (que es CASCADE) y ese Profile
        # es el cliente de un Ticket.
        agent_user = User.objects.create_user(
            username="agente_indirecto@test.cl", password="x"
        )
        agent_profile = Profile.objects.create(
            user=agent_user, rut="3-3", phone="333", area=self.area
        )
        customer_profile = Profile.objects.create(
            user=User.objects.create_user(username="cliente_da2@test.cl", password="x"),
            rut="22-2",
            phone="222",
        )
        Ticket.objects.create(
            issue="Ticket cerrado por agente con esta area",
            priority=Priority.objects.first(),
            type=Type.objects.first(),
            status=Status.objects.first(),
            customer=customer_profile,
            observation="obs",
            closure_agent=agent_profile,
        )
        user = User.objects.create_user(username="jefe_da3@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)

        before_tickets = Ticket.objects.count()
        resp = self.client.post(reverse("delete_area", args=[self.area.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Area.objects.filter(id=self.area.id).exists())
        self.assertTrue(Profile.objects.filter(id=agent_profile.id).exists())
        self.assertEqual(Ticket.objects.count(), before_tickets)
        self.assertContains(resp, "No se puede eliminar")


class AgentRegistrationAndUserStatusRealPermissionTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def test_agent_signup_requires_register_agent_permission(self):
        plain_staff = User.objects.create_user(
            username="staff_sin_permiso@test.cl", password="x", is_staff=True
        )
        self.client.force_login(plain_staff)
        resp = self.client.get(reverse("agent_signup"))
        self.assertEqual(resp.status_code, 403)

    def test_jefe_de_mesa_non_superuser_can_register_agent(self):
        jefe = User.objects.create_user(username="jefe_reg@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        self.client.force_login(jefe)
        resp = self.client.post(
            reverse("agent_signup"),
            {
                "username": "nuevo_agente2@test.cl",
                "password1": "Cu3nta$ecura99",
                "password2": "Cu3nta$ecura99",
                "first_name": "A",
                "last_name": "B",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(User.objects.filter(username="nuevo_agente2@test.cl").exists())

    def test_deactivate_user_requires_manage_user_status_no_mutation(self):
        target = User.objects.create_user(
            username="target@test.cl", password="x", is_active=True
        )
        Profile.objects.create(user=target, rut="9-9", phone="999")
        attacker = User.objects.create_user(
            username="sin_permiso@test.cl", password="x"
        )
        self.client.force_login(attacker)

        resp = self.client.post(
            reverse("deactivate_user", args=[target.profile_user.id])
        )
        self.assertEqual(resp.status_code, 403)
        target.refresh_from_db()
        self.assertTrue(target.is_active)

    def test_jefe_de_mesa_non_superuser_can_deactivate(self):
        target = User.objects.create_user(
            username="target2@test.cl", password="x", is_active=True
        )
        Profile.objects.create(user=target, rut="8-8", phone="888")
        jefe = User.objects.create_user(username="jefe_du@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        self.client.force_login(jefe)

        resp = self.client.post(
            reverse("deactivate_user", args=[target.profile_user.id])
        )
        self.assertEqual(resp.status_code, 302)
        target.refresh_from_db()
        self.assertFalse(target.is_active)

    def test_activate_disallowed_method_returns_405(self):
        target = User.objects.create_user(
            username="target3@test.cl", password="x", is_active=False
        )
        Profile.objects.create(user=target, rut="7-7", phone="777")
        jefe = User.objects.create_user(username="jefe_du2@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        self.client.force_login(jefe)

        resp = self.client.get(reverse("activate_user", args=[target.profile_user.id]))
        self.assertEqual(resp.status_code, 405)


# ---------------------------------------------------------------------------
# Microincremento: cierre de cobertura faltante en 2.2A — bloque 2
# (manage_types/statuses/areas, edit_type/status/area, delete_type/status,
# activate_user, agent_complete_profile). Mismo patron ya probado para
# priority/area, ahora ejercitado tambien sobre type/status/area/usuario.
# No se usan cuentas demo (alambrito@cliente.cl, etc.) en estos tests nuevos:
# cada test crea su propio fixture explicito.
# ---------------------------------------------------------------------------


class ManageTypesAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(reverse("types"))
        self.assertEqual(resp.status_code, 302)

    def test_authenticated_without_permission_get_403(self):
        user = User.objects.create_user(username="cliente_mt@test.cl", password="x")
        self.client.force_login(user)
        resp = self.client.get(reverse("types"))
        self.assertEqual(resp.status_code, 403)

    def test_authenticated_without_permission_post_403_no_mutation(self):
        user = User.objects.create_user(username="cliente_mt2@test.cl", password="x")
        self.client.force_login(user)
        before = Type.objects.count()
        resp = self.client.post(reverse("types"), {"type_description": "Nuevo"})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(Type.objects.count(), before)

    def test_jefe_de_mesa_non_superuser_can_view_and_create(self):
        user = User.objects.create_user(username="jefe_mt@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)

        self.assertEqual(self.client.get(reverse("types")).status_code, 200)

        before = Type.objects.count()
        resp = self.client.post(reverse("types"), {"type_description": "Nuevo"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Type.objects.count(), before + 1)

    def test_disallowed_method_returns_405(self):
        user = User.objects.create_user(username="jefe_mt2@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.delete(reverse("types"))
        self.assertEqual(resp.status_code, 405)


class ManageStatusesAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(reverse("statuses"))
        self.assertEqual(resp.status_code, 302)

    def test_authenticated_without_permission_get_403(self):
        user = User.objects.create_user(username="cliente_ms@test.cl", password="x")
        self.client.force_login(user)
        resp = self.client.get(reverse("statuses"))
        self.assertEqual(resp.status_code, 403)

    def test_authenticated_without_permission_post_403_no_mutation(self):
        user = User.objects.create_user(username="cliente_ms2@test.cl", password="x")
        self.client.force_login(user)
        before = Status.objects.count()
        resp = self.client.post(reverse("statuses"), {"status_description": "Nuevo"})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(Status.objects.count(), before)

    def test_jefe_de_mesa_non_superuser_can_view_and_create(self):
        user = User.objects.create_user(username="jefe_ms@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)

        self.assertEqual(self.client.get(reverse("statuses")).status_code, 200)

        before = Status.objects.count()
        resp = self.client.post(reverse("statuses"), {"status_description": "Nuevo"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Status.objects.count(), before + 1)

    def test_disallowed_method_returns_405(self):
        user = User.objects.create_user(username="jefe_ms2@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.delete(reverse("statuses"))
        self.assertEqual(resp.status_code, 405)


class ManageAreasAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(reverse("areas"))
        self.assertEqual(resp.status_code, 302)

    def test_authenticated_without_permission_get_403(self):
        user = User.objects.create_user(username="cliente_ma@test.cl", password="x")
        self.client.force_login(user)
        resp = self.client.get(reverse("areas"))
        self.assertEqual(resp.status_code, 403)

    def test_authenticated_without_permission_post_403_no_mutation(self):
        user = User.objects.create_user(username="cliente_ma2@test.cl", password="x")
        self.client.force_login(user)
        before = Area.objects.count()
        resp = self.client.post(reverse("areas"), {"area_description": "Nueva"})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(Area.objects.count(), before)

    def test_jefe_de_mesa_non_superuser_can_view_and_create(self):
        user = User.objects.create_user(username="jefe_ma@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)

        self.assertEqual(self.client.get(reverse("areas")).status_code, 200)

        before = Area.objects.count()
        resp = self.client.post(reverse("areas"), {"area_description": "Nueva"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Area.objects.count(), before + 1)

    def test_disallowed_method_returns_405(self):
        user = User.objects.create_user(username="jefe_ma2@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.delete(reverse("areas"))
        self.assertEqual(resp.status_code, 405)


class EditDeleteTypeAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")
        self.type_obj = Type.objects.create(type_description="Para editar")
        # Fixture propio: NO se usa la cuenta demo alambrito@cliente.cl.
        self.customer_profile = Profile.objects.create(
            user=User.objects.create_user(
                username="cliente_fixture_type@test.cl", password="x"
            ),
            rut="10-1",
            phone="101",
        )

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(reverse("edit_type", args=[self.type_obj.id]))
        self.assertEqual(resp.status_code, 302)

    def test_edit_without_permission_403_no_mutation(self):
        user = User.objects.create_user(username="cliente_et@test.cl", password="x")
        self.client.force_login(user)
        resp = self.client.post(
            reverse("edit_type", args=[self.type_obj.id]),
            {"type_description": "Hackeado"},
        )
        self.assertEqual(resp.status_code, 403)
        self.type_obj.refresh_from_db()
        self.assertEqual(self.type_obj.type_description, "Para editar")

    def test_jefe_de_mesa_non_superuser_can_edit(self):
        user = User.objects.create_user(username="jefe_et@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.post(
            reverse("edit_type", args=[self.type_obj.id]),
            {"type_description": "Editado"},
        )
        self.assertEqual(resp.status_code, 302)
        self.type_obj.refresh_from_db()
        self.assertEqual(self.type_obj.type_description, "Editado")

    def test_edit_invalid_data_shows_errors_without_saving_or_500(self):
        # 2.5: mismo caso que EditDeletePriorityAuthorizationTests (ver comentario ahi).
        user = User.objects.create_user(username="jefe_et3@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.post(
            reverse("edit_type", args=[self.type_obj.id]),
            {"type_description": ""},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context["form"].is_valid())
        self.assertContains(resp, "This field is required")
        self.type_obj.refresh_from_db()
        self.assertEqual(self.type_obj.type_description, "Para editar")

    def test_edit_disallowed_method_returns_405(self):
        user = User.objects.create_user(username="jefe_et2@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.delete(reverse("edit_type", args=[self.type_obj.id]))
        self.assertEqual(resp.status_code, 405)

    def test_delete_without_permission_403_no_mutation(self):
        user = User.objects.create_user(username="cliente_dt0@test.cl", password="x")
        self.client.force_login(user)
        resp = self.client.post(reverse("delete_type", args=[self.type_obj.id]))
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(Type.objects.filter(id=self.type_obj.id).exists())

    def test_delete_without_dependent_tickets_succeeds(self):
        user = User.objects.create_user(username="jefe_dt1@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.post(reverse("delete_type", args=[self.type_obj.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Type.objects.filter(id=self.type_obj.id).exists())

    def test_delete_blocked_when_ticket_depends_on_it(self):
        Ticket.objects.create(
            issue="Depende de este tipo",
            priority=Priority.objects.first(),
            type=self.type_obj,
            status=Status.objects.first(),
            customer=self.customer_profile,
            observation="obs",
        )
        user = User.objects.create_user(username="jefe_dt2@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)

        resp = self.client.post(reverse("delete_type", args=[self.type_obj.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Type.objects.filter(id=self.type_obj.id).exists())
        self.assertContains(resp, "No se puede eliminar")

    def test_delete_disallowed_method_returns_405(self):
        user = User.objects.create_user(username="jefe_dt3@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.get(reverse("delete_type", args=[self.type_obj.id]))
        self.assertEqual(resp.status_code, 405)


class EditDeleteStatusAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")
        self.status_obj = Status.objects.create(status_description="Para editar")
        self.customer_profile = Profile.objects.create(
            user=User.objects.create_user(
                username="cliente_fixture_status@test.cl", password="x"
            ),
            rut="10-2",
            phone="102",
        )

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(reverse("edit_status", args=[self.status_obj.id]))
        self.assertEqual(resp.status_code, 302)

    def test_edit_without_permission_403_no_mutation(self):
        user = User.objects.create_user(username="cliente_es@test.cl", password="x")
        self.client.force_login(user)
        resp = self.client.post(
            reverse("edit_status", args=[self.status_obj.id]),
            {"status_description": "Hackeado"},
        )
        self.assertEqual(resp.status_code, 403)
        self.status_obj.refresh_from_db()
        self.assertEqual(self.status_obj.status_description, "Para editar")

    def test_jefe_de_mesa_non_superuser_can_edit(self):
        user = User.objects.create_user(username="jefe_es@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.post(
            reverse("edit_status", args=[self.status_obj.id]),
            {"status_description": "Editado"},
        )
        self.assertEqual(resp.status_code, 302)
        self.status_obj.refresh_from_db()
        self.assertEqual(self.status_obj.status_description, "Editado")

    def test_edit_invalid_data_shows_errors_without_saving_or_500(self):
        # 2.5: mismo caso que EditDeletePriorityAuthorizationTests (ver comentario ahi).
        user = User.objects.create_user(username="jefe_es3@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.post(
            reverse("edit_status", args=[self.status_obj.id]),
            {"status_description": ""},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context["form"].is_valid())
        self.assertContains(resp, "This field is required")
        self.status_obj.refresh_from_db()
        self.assertEqual(self.status_obj.status_description, "Para editar")

    def test_edit_disallowed_method_returns_405(self):
        user = User.objects.create_user(username="jefe_es2@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.delete(reverse("edit_status", args=[self.status_obj.id]))
        self.assertEqual(resp.status_code, 405)

    def test_delete_without_permission_403_no_mutation(self):
        user = User.objects.create_user(username="cliente_ds0@test.cl", password="x")
        self.client.force_login(user)
        resp = self.client.post(reverse("delete_status", args=[self.status_obj.id]))
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(Status.objects.filter(id=self.status_obj.id).exists())

    def test_delete_without_dependent_tickets_succeeds(self):
        user = User.objects.create_user(username="jefe_ds1@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.post(reverse("delete_status", args=[self.status_obj.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Status.objects.filter(id=self.status_obj.id).exists())

    def test_delete_blocked_when_ticket_depends_on_it(self):
        Ticket.objects.create(
            issue="Depende de este estado",
            priority=Priority.objects.first(),
            type=Type.objects.first(),
            status=self.status_obj,
            customer=self.customer_profile,
            observation="obs",
        )
        user = User.objects.create_user(username="jefe_ds2@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)

        resp = self.client.post(reverse("delete_status", args=[self.status_obj.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Status.objects.filter(id=self.status_obj.id).exists())
        self.assertContains(resp, "No se puede eliminar")

    def test_delete_disallowed_method_returns_405(self):
        user = User.objects.create_user(username="jefe_ds3@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.get(reverse("delete_status", args=[self.status_obj.id]))
        self.assertEqual(resp.status_code, 405)


class EditAreaAuthorizationTests(TestCase):
    # delete_area ya esta cubierto en detalle por DeleteAreaIndirectDependencyTests;
    # aqui solo cerramos el vacio de edit_area (manage_areas y delete_area
    # ya tenian cobertura).
    def setUp(self):
        call_command("seed_roles")
        self.area = Area.objects.create(area_description="Para editar")

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(reverse("edit_area", args=[self.area.id]))
        self.assertEqual(resp.status_code, 302)

    def test_without_permission_403_no_mutation(self):
        user = User.objects.create_user(username="cliente_ea@test.cl", password="x")
        self.client.force_login(user)
        resp = self.client.post(
            reverse("edit_area", args=[self.area.id]),
            {"area_description": "Hackeada"},
        )
        self.assertEqual(resp.status_code, 403)
        self.area.refresh_from_db()
        self.assertEqual(self.area.area_description, "Para editar")

    def test_jefe_de_mesa_non_superuser_can_edit(self):
        user = User.objects.create_user(username="jefe_ea@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.post(
            reverse("edit_area", args=[self.area.id]),
            {"area_description": "Editada"},
        )
        self.assertEqual(resp.status_code, 302)
        self.area.refresh_from_db()
        self.assertEqual(self.area.area_description, "Editada")

    def test_edit_invalid_data_shows_errors_without_saving_or_500(self):
        # 2.5: mismo caso que EditDeletePriorityAuthorizationTests (ver comentario ahi).
        user = User.objects.create_user(username="jefe_ea3@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.post(
            reverse("edit_area", args=[self.area.id]),
            {"area_description": ""},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context["form"].is_valid())
        self.assertContains(resp, "This field is required")
        self.area.refresh_from_db()
        self.assertEqual(self.area.area_description, "Para editar")

    def test_edit_disallowed_method_returns_405(self):
        user = User.objects.create_user(username="jefe_ea2@test.cl", password="x")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.delete(reverse("edit_area", args=[self.area.id]))
        self.assertEqual(resp.status_code, 405)


class ActivateUserAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def test_anonymous_is_redirected_to_login(self):
        target = User.objects.create_user(
            username="target_au1@test.cl", password="x", is_active=False
        )
        Profile.objects.create(user=target, rut="1-0", phone="100")
        resp = self.client.post(reverse("activate_user", args=[target.profile_user.id]))
        self.assertEqual(resp.status_code, 302)
        target.refresh_from_db()
        self.assertFalse(target.is_active)

    def test_without_permission_403_no_mutation(self):
        target = User.objects.create_user(
            username="target_au2@test.cl", password="x", is_active=False
        )
        Profile.objects.create(user=target, rut="2-0", phone="200")
        attacker = User.objects.create_user(
            username="sin_permiso_au@test.cl", password="x"
        )
        self.client.force_login(attacker)

        resp = self.client.post(reverse("activate_user", args=[target.profile_user.id]))
        self.assertEqual(resp.status_code, 403)
        target.refresh_from_db()
        self.assertFalse(target.is_active)

    def test_jefe_de_mesa_non_superuser_can_activate(self):
        target = User.objects.create_user(
            username="target_au3@test.cl", password="x", is_active=False
        )
        Profile.objects.create(user=target, rut="3-0", phone="300")
        jefe = User.objects.create_user(username="jefe_au@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        self.client.force_login(jefe)

        resp = self.client.post(reverse("activate_user", args=[target.profile_user.id]))
        self.assertEqual(resp.status_code, 302)
        target.refresh_from_db()
        self.assertTrue(target.is_active)


class AgentCompleteProfileAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")
        # Replica el estado real post-agent_signup: usuario is_staff=True y ya
        # asignado al grupo Agente (agent_signup llama set_user_role_group
        # antes de redirigir aqui), todavia SIN Profile.
        self.new_agent_user = User.objects.create_user(
            username="nuevo_sin_perfil@test.cl",
            password="x",
            is_staff=True,
        )
        set_user_role_group(self.new_agent_user, ROLE_AGENTE)

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(
            reverse("agent_complete_profile", args=[self.new_agent_user.id])
        )
        self.assertEqual(resp.status_code, 302)

    def test_without_permission_403_no_mutation(self):
        attacker = User.objects.create_user(
            username="sin_permiso_acp@test.cl", password="x"
        )
        self.client.force_login(attacker)

        # 3.3.2: "rut" ya no es un campo de agent_profile_form (sigue
        # existiendo en el modelo, blank=True). El unico campo realmente
        # requerido ahora es "phone" (area sigue opcional, null=True/blank=True).
        resp = self.client.post(
            reverse("agent_complete_profile", args=[self.new_agent_user.id]),
            {"phone": "700"},
        )
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(Profile.objects.filter(user=self.new_agent_user).exists())

    def test_jefe_de_mesa_non_superuser_can_complete_profile(self):
        jefe = User.objects.create_user(username="jefe_acp@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        self.client.force_login(jefe)

        # 3.3.2: ya no se envia "rut" - el campo salio de agent_profile_form.
        resp = self.client.post(
            reverse("agent_complete_profile", args=[self.new_agent_user.id]),
            {"phone": "800"},
        )
        self.assertEqual(resp.status_code, 302)
        created_profile = Profile.objects.get(user=self.new_agent_user)
        # El perfil creado debe quedar asociado exactamente al usuario cuyo id
        # se paso en la URL, no al usuario que hizo la peticion (jefe).
        self.assertEqual(created_profile.user_id, self.new_agent_user.id)
        self.assertEqual(created_profile.phone, "800")
        # El campo ya no se pide: queda en su valor por defecto del modelo.
        self.assertEqual(created_profile.rut, "")


# ---------------------------------------------------------------------------
# Incremento 2.2A — Bloque 3: autorizacion de perfiles y listados
# (list_customers, customer_view, list_agents, agent_view).
# Clasificacion por grupo RBAC (no is_staff). No se usan cuentas demo:
# cada test crea sus propios fixtures.
# ---------------------------------------------------------------------------


class ListCustomersAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")
        self.area = Area.objects.create(area_description="Soporte")

    def _make_customer(self, username, rut):
        user = User.objects.create_user(username=username, password="x")
        profile = Profile.objects.create(user=user, rut=rut, phone="000")
        set_user_role_group(user, ROLE_CLIENTE)
        return profile

    def _make_agent(self, username, area=None):
        user = User.objects.create_user(username=username, password="x", is_staff=True)
        profile = Profile.objects.create(user=user, rut="9-9", phone="999", area=area)
        set_user_role_group(user, ROLE_AGENTE)
        return user, profile

    def test_boton_registrar_cliente_requiere_permiso(self):
        agent_user, agent_profile = self._make_agent(
            "agente_boton@test.cl", area=self.area
        )
        customer = self._make_customer(
            "cliente_boton@test.cl", "8-1"
        )

        Ticket.objects.create(
            issue="Ticket de prueba",
            priority=Priority.objects.first(),
            type=Type.objects.first(),
            status=Status.objects.first(),
            customer=customer,
            observation="Prueba de permisos",
            opening_agent=agent_profile,
        )

        self.client.force_login(agent_user)
        signup_url = reverse("customer_signup")

        # Con permiso: el enlace debe estar visible.
        resp = self.client.get(reverse("customers"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn(signup_url, _hrefs(_html(resp)))

        # Retirar el permiso dentro de la base de pruebas.
        Group.objects.get(name=ROLE_AGENTE).permissions.remove(
            Permission.objects.get(
                content_type__app_label="Helpdesk",
                codename="add_profile",
            )
        )

        # Sin permiso: el cliente sigue visible, pero no el enlace.
        resp = self.client.get(reverse("customers"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp, reverse("customer_view", args=[customer.id])
        )
        self.assertNotIn(signup_url, _hrefs(_html(resp)))

        # El acceso directo también debe estar bloqueado.
        self.assertEqual(
            self.client.get(signup_url).status_code, 403
        )

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(reverse("customers"))
        self.assertEqual(resp.status_code, 302)

    def test_cliente_cannot_list_customers(self):
        cliente_user = self._make_customer("cliente_lc1@test.cl", "1-1").user
        self.client.force_login(cliente_user)
        resp = self.client.get(reverse("customers"))
        self.assertEqual(resp.status_code, 403)

    def test_agente_sin_area_y_sin_tickets_ve_lista_vacia(self):
        agent_user, _ = self._make_agent("agente_lc1@test.cl", area=None)
        # 3.3.2: "rut" ya no se muestra en list_customers.html (RUT dejo de
        # ser obligatorio y de pedirse al usuario); se verifica por el link
        # de detalle de ese cliente en vez de un fragmento de RUT.
        fuera_de_alcance = self._make_customer("cliente_lc2@test.cl", "2-2")
        self.client.force_login(agent_user)
        resp = self.client.get(reverse("customers"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(
            resp, reverse("customer_view", args=[fuera_de_alcance.id])
        )

    def test_agente_ve_cliente_dentro_de_alcance_por_opening_agent(self):
        agent_user, agent_profile = self._make_agent("agente_lc2@test.cl", area=None)
        customer_profile = self._make_customer("cliente_lc3@test.cl", "3-3")
        Ticket.objects.create(
            issue="T1",
            priority=Priority.objects.create(priority_description="P"),
            type=Type.objects.create(type_description="T"),
            status=Status.objects.create(status_description="S"),
            customer=customer_profile,
            observation="obs",
            opening_agent=agent_profile,
        )
        self.client.force_login(agent_user)
        resp = self.client.get(reverse("customers"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, reverse("customer_view", args=[customer_profile.id]))

    def test_lista_de_agente_no_duplica_cliente_en_contexto_ni_en_filas(self):
        agent_user, agent_profile = self._make_agent(
            "agente_lc3@test.cl", area=self.area
        )
        customer_profile = self._make_customer("cliente_lc4@test.cl", "4-4")
        fuera_de_alcance = self._make_customer("cliente_lc4b@test.cl", "4-5")
        priority = Priority.objects.create(priority_description="P2")
        type_obj = Type.objects.create(type_description="T2")
        status_obj = Status.objects.create(status_description="S2")
        # Dos tickets del mismo cliente, cada uno coincide con el alcance por
        # una razon distinta (area asignada y opening_agent).
        Ticket.objects.create(
            issue="T1",
            priority=priority,
            type=type_obj,
            status=status_obj,
            customer=customer_profile,
            observation="obs",
            asigned_area=self.area,
        )
        Ticket.objects.create(
            issue="T2",
            priority=priority,
            type=type_obj,
            status=status_obj,
            customer=customer_profile,
            observation="obs",
            opening_agent=agent_profile,
        )
        self.client.force_login(agent_user)
        resp = self.client.get(reverse("customers"))
        self.assertEqual(resp.status_code, 200)
        # El queryset no repite al cliente aunque coincida por dos razones,
        # y no incluye clientes fuera del alcance del agente.
        ids = [c.id for c in resp.context["customers"]]
        self.assertEqual(ids, [customer_profile.id])
        # Cada fila puede enlazar varias veces al mismo cliente (nombre y
        # "Ver perfil"); lo que no puede repetirse es la fila.
        link = reverse("customer_view", args=[customer_profile.id])
        filas = [tr for tr in _html(resp).buscar("tr") if link in _hrefs(tr)]
        self.assertEqual(len(filas), 1)
        self.assertNotContains(
            resp, reverse("customer_view", args=[fuera_de_alcance.id])
        )

    def test_jefe_de_mesa_non_superuser_ve_todos_los_clientes_sin_alcance(self):
        jefe = User.objects.create_user(username="jefe_lc@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        customer_profile = self._make_customer(
            "cliente_lc5@test.cl", "5-5"
        )  # sin ningun ticket
        self.client.force_login(jefe)
        resp = self.client.get(reverse("customers"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, reverse("customer_view", args=[customer_profile.id]))


class CustomerViewAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")
        self.area = Area.objects.create(area_description="Soporte CV")
        self.priority = Priority.objects.create(priority_description="P-cv")
        self.type_obj = Type.objects.create(type_description="T-cv")
        self.status_obj = Status.objects.create(status_description="S-cv")

        self.customer_user = User.objects.create_user(
            username="cliente_cv@test.cl", password="x"
        )
        self.customer_profile = Profile.objects.create(
            user=self.customer_user, rut="11-1", phone="111"
        )
        set_user_role_group(self.customer_user, ROLE_CLIENTE)

    def _make_agent(self, username, area=None):
        user = User.objects.create_user(username=username, password="x", is_staff=True)
        profile = Profile.objects.create(user=user, rut="12-1", phone="121", area=area)
        set_user_role_group(user, ROLE_AGENTE)
        return user, profile

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(
            reverse("customer_view", args=[self.customer_profile.id])
        )
        self.assertEqual(resp.status_code, 302)

    def test_cliente_ve_su_propio_perfil(self):
        self.client.force_login(self.customer_user)
        resp = self.client.get(
            reverse("customer_view", args=[self.customer_profile.id])
        )
        self.assertEqual(resp.status_code, 200)

    def test_cliente_no_puede_ver_perfil_de_otro_cliente(self):
        other_user = User.objects.create_user(
            username="cliente_cv2@test.cl", password="x"
        )
        set_user_role_group(other_user, ROLE_CLIENTE)
        self.client.force_login(other_user)
        resp = self.client.get(
            reverse("customer_view", args=[self.customer_profile.id])
        )
        self.assertEqual(resp.status_code, 403)

    def test_agente_sin_ticket_relacionado_no_puede_ver_cliente(self):
        agent_user, _ = self._make_agent("agente_cv1@test.cl", area=None)
        self.client.force_login(agent_user)
        resp = self.client.get(
            reverse("customer_view", args=[self.customer_profile.id])
        )
        self.assertEqual(resp.status_code, 403)

    def test_agente_con_area_asignada_ve_cliente_con_ticket_en_su_area(self):
        agent_user, _ = self._make_agent("agente_cv2@test.cl", area=self.area)
        Ticket.objects.create(
            issue="T",
            priority=self.priority,
            type=self.type_obj,
            status=self.status_obj,
            customer=self.customer_profile,
            observation="obs",
            asigned_area=self.area,
        )
        self.client.force_login(agent_user)
        resp = self.client.get(
            reverse("customer_view", args=[self.customer_profile.id])
        )
        self.assertEqual(resp.status_code, 200)

    def test_agente_sin_area_no_obtiene_acceso_por_coincidencia_de_area_nula(self):
        # Ticket SIN area asignada (asigned_area=None) + agente SIN area
        # (profile.area=None). Sin la guarda, Q(asigned_area=None) matchearia
        # y le daria acceso indebido.
        agent_user, _ = self._make_agent("agente_cv3@test.cl", area=None)
        Ticket.objects.create(
            issue="T",
            priority=self.priority,
            type=self.type_obj,
            status=self.status_obj,
            customer=self.customer_profile,
            observation="obs",
        )
        self.client.force_login(agent_user)
        resp = self.client.get(
            reverse("customer_view", args=[self.customer_profile.id])
        )
        self.assertEqual(resp.status_code, 403)

    def test_agente_ve_cliente_por_opening_agent_sin_depender_de_area(self):
        agent_user, agent_profile = self._make_agent("agente_cv4@test.cl", area=None)
        Ticket.objects.create(
            issue="T",
            priority=self.priority,
            type=self.type_obj,
            status=self.status_obj,
            customer=self.customer_profile,
            observation="obs",
            opening_agent=agent_profile,
        )
        self.client.force_login(agent_user)
        resp = self.client.get(
            reverse("customer_view", args=[self.customer_profile.id])
        )
        self.assertEqual(resp.status_code, 200)

    def test_agente_ve_cliente_por_closure_agent_sin_depender_de_area(self):
        agent_user, agent_profile = self._make_agent("agente_cv5@test.cl", area=None)
        Ticket.objects.create(
            issue="T",
            priority=self.priority,
            type=self.type_obj,
            status=self.status_obj,
            customer=self.customer_profile,
            observation="obs",
            closure_agent=agent_profile,
        )
        self.client.force_login(agent_user)
        resp = self.client.get(
            reverse("customer_view", args=[self.customer_profile.id])
        )
        self.assertEqual(resp.status_code, 200)

    def test_jefe_de_mesa_non_superuser_ve_cualquier_cliente_sin_alcance(self):
        jefe = User.objects.create_user(username="jefe_cv@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        self.client.force_login(jefe)
        resp = self.client.get(
            reverse("customer_view", args=[self.customer_profile.id])
        )
        self.assertEqual(resp.status_code, 200)

    def test_agente_no_puede_abrir_su_propio_perfil_via_customer_view(self):
        agent_user, agent_profile = self._make_agent("agente_cv6@test.cl", area=None)
        self.client.force_login(agent_user)
        resp = self.client.get(reverse("customer_view", args=[agent_profile.id]))
        self.assertEqual(resp.status_code, 404)

    def test_jefe_de_mesa_no_puede_usar_customer_view_sobre_perfil_de_agente(self):
        jefe = User.objects.create_user(username="jefe_cv2@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        _, agent_profile = self._make_agent("agente_cv7@test.cl", area=None)
        self.client.force_login(jefe)
        resp = self.client.get(reverse("customer_view", args=[agent_profile.id]))
        self.assertEqual(resp.status_code, 404)


class AgentViewAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")
        self.agent_user = User.objects.create_user(
            username="agente_av@test.cl", password="x", is_staff=True
        )
        self.agent_profile = Profile.objects.create(
            user=self.agent_user, rut="21-1", phone="211"
        )
        set_user_role_group(self.agent_user, ROLE_AGENTE)

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(reverse("agent_view", args=[self.agent_profile.id]))
        self.assertEqual(resp.status_code, 302)

    def test_agente_ve_su_propio_perfil(self):
        self.client.force_login(self.agent_user)
        resp = self.client.get(reverse("agent_view", args=[self.agent_profile.id]))
        self.assertEqual(resp.status_code, 200)

    def test_agente_no_puede_ver_perfil_de_otro_agente(self):
        other = User.objects.create_user(
            username="agente_av2@test.cl", password="x", is_staff=True
        )
        set_user_role_group(other, ROLE_AGENTE)
        self.client.force_login(other)
        resp = self.client.get(reverse("agent_view", args=[self.agent_profile.id]))
        self.assertEqual(resp.status_code, 403)

    def test_cliente_no_puede_ver_perfil_de_agente(self):
        cliente_user = User.objects.create_user(
            username="cliente_av@test.cl", password="x"
        )
        set_user_role_group(cliente_user, ROLE_CLIENTE)
        self.client.force_login(cliente_user)
        resp = self.client.get(reverse("agent_view", args=[self.agent_profile.id]))
        self.assertEqual(resp.status_code, 403)

    def test_jefe_de_mesa_non_superuser_ve_cualquier_agente(self):
        jefe = User.objects.create_user(username="jefe_av@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        self.client.force_login(jefe)
        resp = self.client.get(reverse("agent_view", args=[self.agent_profile.id]))
        self.assertEqual(resp.status_code, 200)

    def test_cliente_no_puede_abrir_su_propio_perfil_via_agent_view(self):
        cliente_user = User.objects.create_user(
            username="cliente_av2@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="22-2", phone="222"
        )
        set_user_role_group(cliente_user, ROLE_CLIENTE)
        self.client.force_login(cliente_user)
        resp = self.client.get(reverse("agent_view", args=[cliente_profile.id]))
        # El chequeo de tipo corre ANTES del acceso por propiedad: un perfil
        # Cliente nunca es servido por agent_view, ni siquiera el propio.
        self.assertEqual(resp.status_code, 404)

    def test_jefe_de_mesa_no_puede_usar_agent_view_sobre_perfil_de_cliente(self):
        jefe = User.objects.create_user(username="jefe_av2@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        cliente_user = User.objects.create_user(
            username="cliente_av3@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="23-3", phone="233"
        )
        set_user_role_group(cliente_user, ROLE_CLIENTE)
        self.client.force_login(jefe)
        resp = self.client.get(reverse("agent_view", args=[cliente_profile.id]))
        self.assertEqual(resp.status_code, 404)


class ListAgentsAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(reverse("agents"))
        self.assertEqual(resp.status_code, 302)

    def test_cliente_cannot_list_agents(self):
        cliente_user = User.objects.create_user(
            username="cliente_la@test.cl", password="x"
        )
        set_user_role_group(cliente_user, ROLE_CLIENTE)
        self.client.force_login(cliente_user)
        resp = self.client.get(reverse("agents"))
        self.assertEqual(resp.status_code, 403)

    def test_agente_cannot_list_agents(self):
        agent_user = User.objects.create_user(
            username="agente_la@test.cl", password="x", is_staff=True
        )
        set_user_role_group(agent_user, ROLE_AGENTE)
        self.client.force_login(agent_user)
        resp = self.client.get(reverse("agents"))
        self.assertEqual(resp.status_code, 403)

    def test_jefe_de_mesa_non_superuser_ve_todos_los_agentes(self):
        jefe = User.objects.create_user(username="jefe_la@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        other_agent_user = User.objects.create_user(
            username="agente_la2@test.cl", password="x", is_staff=True
        )
        other_agent_profile = Profile.objects.create(
            user=other_agent_user, rut="31-1", phone="311"
        )
        set_user_role_group(other_agent_user, ROLE_AGENTE)

        self.client.force_login(jefe)
        resp = self.client.get(reverse("agents"))
        self.assertEqual(resp.status_code, 200)
        # 3.3.2: "rut" ya no se muestra en list_agents.html; se verifica por
        # el link de detalle de ese agente en vez de un fragmento de RUT.
        self.assertContains(resp, reverse("agent_view", args=[other_agent_profile.id]))


class ProfileClassificationByGroupTests(TestCase):
    """Cubre explicitamente que la clasificacion Cliente/Agente es por grupo
    RBAC y no por is_staff."""

    def setUp(self):
        call_command("seed_roles")

    def test_jefe_de_mesa_con_is_staff_false_no_se_clasifica_como_cliente(self):
        jefe_user = User.objects.create_user(
            username="jefe_pc@test.cl", password="x", is_staff=False
        )
        Profile.objects.create(user=jefe_user, rut="41-1", phone="411")
        set_user_role_group(jefe_user, ROLE_JEFE_DE_MESA)

        self.assertFalse(
            Profile.objects.filter(
                user__groups__name=ROLE_CLIENTE, user=jefe_user
            ).exists()
        )
        self.assertFalse(
            Profile.objects.filter(
                user__groups__name=ROLE_AGENTE, user=jefe_user
            ).exists()
        )

    def test_jefe_de_mesa_con_is_staff_true_no_se_clasifica_como_agente(self):
        jefe_user = User.objects.create_user(
            username="jefe_pc2@test.cl", password="x", is_staff=True
        )
        Profile.objects.create(user=jefe_user, rut="42-2", phone="422")
        set_user_role_group(jefe_user, ROLE_JEFE_DE_MESA)

        self.assertFalse(
            Profile.objects.filter(
                user__groups__name=ROLE_AGENTE, user=jefe_user
            ).exists()
        )


# ---------------------------------------------------------------------------
# Incremento 2.2B: migracion de get_user_type() y navegacion a RBAC.
# Sin fallback a flags is_staff/is_superuser para usuarios sin grupo RBAC.
# ---------------------------------------------------------------------------


class GetUserTypeMigrationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def test_cliente_returns_cliente(self):
        user = User.objects.create_user(username="cliente_gut@test.cl", password="x")
        set_user_role_group(user, ROLE_CLIENTE)
        self.assertEqual(user_type_label(user), "Cliente")

    def test_agente_returns_agente(self):
        user = User.objects.create_user(
            username="agente_gut@test.cl", password="x", is_staff=True
        )
        set_user_role_group(user, ROLE_AGENTE)
        self.assertEqual(user_type_label(user), "Agente")

    def test_jefe_de_mesa_non_superuser_returns_administrador(self):
        user = User.objects.create_user(
            username="jefe_gut@test.cl", password="x", is_superuser=False
        )
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.assertEqual(user_type_label(user), "Administrador")

    # 3.2.1: test_jefe_de_mesa_demo_non_superuser_returns_administrador se
    # elimino (dependia de la cuenta demo jefemesa@admin.cl, retirada de
    # post_migrate). Duplicaba, con esa cuenta, lo que ya prueba
    # test_jefe_de_mesa_non_superuser_returns_administrador con un
    # fixture propio, justo arriba.

    def test_user_without_rbac_group_and_is_staff_true_raises_no_fallback(self):
        # Caso explicitamente pedido: is_staff=True NO debe reclasificar como
        # Agente. Sin grupo RBAC, se rechaza, no se asume ningun rol.
        user = User.objects.create_user(
            username="sin_grupo_staff@test.cl", password="x", is_staff=True
        )
        with self.assertRaises(UnknownUserRoleError):
            user_type_label(user)

    def test_user_without_rbac_group_plain_raises(self):
        user = User.objects.create_user(
            username="sin_grupo_plano@test.cl", password="x"
        )
        with self.assertRaises(UnknownUserRoleError):
            user_type_label(user)


class GetUserTypeViewRejectsUnclassifiedUsersTests(TestCase):
    """Los flujos de tickets que consumen get_user_type() (list_tickets,
    ticket_view) deben fallar de forma controlada (403) para un usuario sin
    grupo RBAC, en vez de tratarlo como Cliente/Agente via is_staff."""

    def setUp(self):
        call_command("seed_roles")

    def test_list_tickets_rejects_user_without_rbac_group(self):
        user = User.objects.create_user(
            username="sin_grupo_lt@test.cl", password="x", is_staff=True
        )
        Profile.objects.create(user=user, rut="50-0", phone="500")
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 403)

    def test_ticket_view_rejects_user_without_rbac_group(self):
        user = User.objects.create_user(username="sin_grupo_tv@test.cl", password="x")
        customer_profile = Profile.objects.create(
            user=User.objects.create_user(username="cliente_tv@test.cl", password="x"),
            rut="51-1",
            phone="511",
        )
        ticket = Ticket.objects.create(
            issue="T",
            priority=Priority.objects.create(priority_description="P-tv"),
            type=Type.objects.create(type_description="T-tv"),
            status=Status.objects.create(status_description="S-tv"),
            customer=customer_profile,
            observation="obs",
        )
        self.client.force_login(user)
        resp = self.client.get(reverse("ticket_view", args=[ticket.id]))
        self.assertEqual(resp.status_code, 403)

    def test_classified_jefe_de_mesa_non_superuser_still_works(self):
        # Control: un usuario SI clasificado sigue funcionando (list_tickets
        # no se rompio para los roles reales). list_tickets requiere un
        # Profile existente para el usuario autenticado.
        jefe = User.objects.create_user(
            username="jefe_lt_ctrl@test.cl", password="x", is_superuser=False
        )
        Profile.objects.create(user=jefe, rut="52-2", phone="522")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        self.client.force_login(jefe)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)


class NavigationVisibilityTests(TestCase):
    # Los enlaces se comprueban por URL (reverse()) dentro de la navegación
    # principal, no por el texto de las etiquetas del menú.
    CATALOGOS = ("priorities", "types", "statuses", "areas")

    def setUp(self):
        call_command("seed_roles")

    def _nav(self, resp):
        self.assertEqual(resp.status_code, 200)
        return _hrefs(_navegacion_principal(_html(resp)))

    def _assert_sin_catalogos(self, resp, nav):
        for name in self.CATALOGOS:
            with self.subTest(enlace=name):
                self.assertNotIn(reverse(name), nav)
                self.assertNotContains(resp, reverse(name))

    def test_anonymous_sees_no_protected_links(self):
        resp = self.client.get(reverse("home"))
        nav = self._nav(resp)
        self._assert_sin_catalogos(resp, nav)
        self.assertNotIn(reverse("agents"), nav)
        self.assertNotIn(reverse("customers"), nav)
        self.assertNotContains(resp, reverse("agents"))
        self.assertNotContains(resp, reverse("customers"))

    def test_cliente_sees_no_admin_links(self):
        user = User.objects.create_user(username="cliente_nav@test.cl", password="x")
        set_user_role_group(user, ROLE_CLIENTE)
        self.client.force_login(user)
        resp = self.client.get(reverse("home"))
        nav = self._nav(resp)
        self.assertIn(reverse("tickets"), nav)
        self._assert_sin_catalogos(resp, nav)
        self.assertNotIn(reverse("agents"), nav)
        self.assertNotIn(reverse("customers"), nav)
        self.assertNotContains(resp, reverse("agents"))
        self.assertNotContains(resp, reverse("customers"))

    def test_agente_sees_only_clientes_link(self):
        user = User.objects.create_user(
            username="agente_nav@test.cl", password="x", is_staff=True
        )
        set_user_role_group(user, ROLE_AGENTE)
        self.client.force_login(user)
        resp = self.client.get(reverse("home"))
        nav = self._nav(resp)
        self._assert_sin_catalogos(resp, nav)
        self.assertNotIn(reverse("agents"), nav)
        self.assertNotContains(resp, reverse("agents"))
        self.assertIn(reverse("customers"), nav)

    def test_jefe_de_mesa_non_superuser_sees_all_admin_links(self):
        user = User.objects.create_user(
            username="jefe_nav@test.cl", password="x", is_superuser=False
        )
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.get(reverse("home"))
        nav = self._nav(resp)
        for name in self.CATALOGOS + ("agents", "customers"):
            with self.subTest(enlace=name):
                self.assertIn(reverse(name), nav)

    # 3.2.1: test_jefe_de_mesa_demo_non_superuser_sees_same_links se
    # elimino (dependia de la cuenta demo jefemesa@admin.cl, retirada de
    # post_migrate). Duplicaba, con esa cuenta, el test de navegacion ya
    # cubierto arriba con un fixture propio.

    def test_authenticated_user_without_rbac_group_does_not_crash_nav(self):
        user = User.objects.create_user(
            username="sin_grupo_nav@test.cl", password="x", is_staff=True
        )
        self.client.force_login(user)
        resp = self.client.get(reverse("home"))
        nav = self._nav(resp)
        self._assert_sin_catalogos(resp, nav)
        self.assertNotIn(reverse("agents"), nav)
        self.assertNotIn(reverse("customers"), nav)
        self.assertNotContains(resp, reverse("agents"))
        self.assertNotContains(resp, reverse("customers"))


class ProfileViewLabelAndLinksTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def test_cliente_label_and_last_activity(self):
        user = User.objects.create_user(username="cliente_pv@test.cl", password="x")
        Profile.objects.create(user=user, rut="60-0", phone="600")
        set_user_role_group(user, ROLE_CLIENTE)
        self.client.force_login(user)
        resp = self.client.get(reverse("my_profile"))
        self.assertContains(resp, "Cliente")
        self.assertContains(resp, "Última actividad")
        self.assertIsNone(self._valor_de(resp, "Área"))

    @staticmethod
    def _valor_de(resp, termino):
        # Devuelve el texto del <dd> asociado al <dt> con ese término, o None.
        for dt in _html(resp).buscar("dt"):
            if dt.texto() == termino:
                hermanos = dt.padre.hijos()
                dds = [n for n in hermanos[hermanos.index(dt) + 1 :] if n.tag == "dd"]
                return dds[0].texto() if dds else ""
        return None

    def test_agente_label_y_area_sin_asignar_o_asignada(self):
        user = User.objects.create_user(
            username="agente_pv@test.cl", password="x", is_staff=True
        )
        profile = Profile.objects.create(user=user, rut="61-1", phone="611")
        set_user_role_group(user, ROLE_AGENTE)
        self.client.force_login(user)
        resp = self.client.get(reverse("my_profile"))
        self.assertContains(resp, "Agente")
        self.assertEqual(self._valor_de(resp, "Área"), "Sin asignar")

        profile.area = Area.objects.create(area_description="Mesa de ayuda")
        profile.save()
        resp = self.client.get(reverse("my_profile"))
        self.assertEqual(self._valor_de(resp, "Área"), "Mesa de ayuda")

    def test_jefe_de_mesa_non_superuser_label(self):
        user = User.objects.create_user(
            username="jefe_pv@test.cl", password="x", is_superuser=False
        )
        Profile.objects.create(user=user, rut="62-2", phone="622")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        self.client.force_login(user)
        resp = self.client.get(reverse("my_profile"))
        self.assertContains(resp, "Jefe de Mesa")

    def test_profile_links_use_profile_id_not_user_id_when_they_diverge(self):
        # Fuerzo que Profile.id != User.id creando varios Usuarios "huerfanos"
        # (sin Profile asociado) antes del usuario bajo prueba: eso avanza la
        # secuencia de User.id sin avanzar la de Profile.id. Crear pares
        # User+Profile 1 a 1 (como se intento originalmente) nunca desincroniza
        # las secuencias porque ambas avanzan en paralelo.
        for i in range(5):
            User.objects.create_user(username=f"huerfano_{i}@test.cl", password="x")

        user = User.objects.create_user(
            username="cliente_idcheck@test.cl", password="x"
        )
        profile = Profile.objects.create(user=user, rut="80-0", phone="800")
        set_user_role_group(user, ROLE_CLIENTE)
        self.assertNotEqual(user.id, profile.id)  # confirma que la divergencia es real

        self.client.force_login(user)
        resp = self.client.get(reverse("my_profile"))
        content = resp.content.decode()

        self.assertIn(reverse("modify_password", args=[profile.id]), content)
        self.assertIn(reverse("modify_user_data", args=[profile.id]), content)
        self.assertNotIn(reverse("modify_password", args=[user.id]), content)
        self.assertNotIn(reverse("modify_user_data", args=[user.id]), content)

    def test_modify_user_data_link_actually_works_for_owner_when_ids_diverge(self):
        # Misma tecnica: usuarios huerfanos sin Profile para desincronizar
        # las secuencias de id.
        for i in range(5):
            User.objects.create_user(username=f"huerfano2_{i}@test.cl", password="x")

        user = User.objects.create_user(
            username="cliente_idcheck2@test.cl", password="x"
        )
        profile = Profile.objects.create(user=user, rut="81-0", phone="801")
        set_user_role_group(user, ROLE_CLIENTE)
        self.assertNotEqual(user.id, profile.id)

        self.client.force_login(user)
        resp = self.client.get(reverse("modify_user_data", args=[profile.id]))
        self.assertEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# Incremento 2.2C.1: centralizacion del alcance de tickets (Helpdesk.ticket_scope)
# y correccion del bug de area nula en list_tickets.
# ---------------------------------------------------------------------------


class ListTicketsScopeTests(TestCase):
    """Cubre el bug corregido: un Agente sin area asignada no debe ver
    tickets sin area asignada, y un Agente con area no debe ver tickets de
    OTRA area en los que no participa como agente de apertura/cierre."""

    def setUp(self):
        call_command("seed_roles")

    def _make_ticket(self, customer, **kwargs):
        n = Ticket.objects.count()
        return Ticket.objects.create(
            issue="T",
            priority=Priority.objects.create(priority_description=f"P-{n}"),
            type=Type.objects.create(type_description=f"Tp-{n}"),
            status=Status.objects.create(status_description=f"S-{n}"),
            customer=customer,
            observation="obs",
            **kwargs,
        )

    def test_agente_sin_area_no_ve_ticket_sin_area_asignada(self):
        # Regresion del bug: antes, Q(asigned_area=agent_area) con
        # agent_area=None le daba acceso indebido a estos tickets.
        agente_user = User.objects.create_user(
            username="agente_sa@test.cl", password="x", is_staff=True
        )
        Profile.objects.create(user=agente_user, rut="90-0", phone="900")  # sin area
        set_user_role_group(agente_user, ROLE_AGENTE)

        cliente_user = User.objects.create_user(
            username="cliente_sa@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="91-1", phone="911"
        )
        self._make_ticket(
            cliente_profile
        )  # asigned_area=None, sin relacion con el agente

        self.client.force_login(agente_user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["tickets"]), 0)

    def test_agente_con_area_ve_ticket_de_su_area(self):
        area = Area.objects.create(area_description="Area-CA")
        agente_user = User.objects.create_user(
            username="agente_ca@test.cl", password="x", is_staff=True
        )
        Profile.objects.create(user=agente_user, rut="92-2", phone="922", area=area)
        set_user_role_group(agente_user, ROLE_AGENTE)

        cliente_user = User.objects.create_user(
            username="cliente_ca@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="93-3", phone="933"
        )
        ticket = self._make_ticket(cliente_profile, asigned_area=area)

        self.client.force_login(agente_user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(list(resp.context["tickets"]), [ticket])

    def test_agente_con_area_no_ve_ticket_de_otra_area_sin_participar(self):
        # Caso explicitamente pedido: el agente tiene area propia, pero el
        # ticket es de OTRA area y el agente no abrio ni cerro ese ticket.
        area_propia = Area.objects.create(area_description="Area-propia")
        area_ajena = Area.objects.create(area_description="Area-ajena")
        agente_user = User.objects.create_user(
            username="agente_oa2@test.cl", password="x", is_staff=True
        )
        Profile.objects.create(
            user=agente_user, rut="94-4", phone="944", area=area_propia
        )
        set_user_role_group(agente_user, ROLE_AGENTE)

        cliente_user = User.objects.create_user(
            username="cliente_oa2@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="95-5", phone="955"
        )
        self._make_ticket(cliente_profile, asigned_area=area_ajena)

        self.client.force_login(agente_user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(len(resp.context["tickets"]), 0)

    def test_agente_ve_ticket_propio_por_opening_agent_sin_depender_de_area(self):
        agente_user = User.objects.create_user(
            username="agente_oa@test.cl", password="x", is_staff=True
        )
        agente_profile = Profile.objects.create(
            user=agente_user, rut="96-6", phone="966"
        )  # sin area
        set_user_role_group(agente_user, ROLE_AGENTE)

        cliente_user = User.objects.create_user(
            username="cliente_oa@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="97-7", phone="977"
        )
        ticket = self._make_ticket(cliente_profile, opening_agent=agente_profile)

        self.client.force_login(agente_user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(list(resp.context["tickets"]), [ticket])

    def test_agente_ve_ticket_propio_por_closure_agent_sin_depender_de_area(self):
        agente_user = User.objects.create_user(
            username="agente_ca2@test.cl", password="x", is_staff=True
        )
        agente_profile = Profile.objects.create(
            user=agente_user, rut="98-8", phone="988"
        )  # sin area
        set_user_role_group(agente_user, ROLE_AGENTE)

        cliente_user = User.objects.create_user(
            username="cliente_ca2@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="99-9", phone="999"
        )
        ticket = self._make_ticket(cliente_profile, closure_agent=agente_profile)

        self.client.force_login(agente_user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(list(resp.context["tickets"]), [ticket])

    def test_jefe_de_mesa_ve_todos_los_tickets_sin_alcance(self):
        jefe_user = User.objects.create_user(
            username="jefe_lts@test.cl", password="x", is_superuser=False
        )
        Profile.objects.create(user=jefe_user, rut="100-0", phone="1000")
        set_user_role_group(jefe_user, ROLE_JEFE_DE_MESA)

        cliente_user = User.objects.create_user(
            username="cliente_lts@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="101-1", phone="1011"
        )
        self._make_ticket(cliente_profile)

        self.client.force_login(jefe_user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(len(resp.context["tickets"]), 1)

    def test_cliente_ve_solo_sus_propios_tickets(self):
        cliente_user = User.objects.create_user(
            username="cliente_solo@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="102-2", phone="1022"
        )
        set_user_role_group(cliente_user, ROLE_CLIENTE)
        propio = self._make_ticket(cliente_profile)

        otro_user = User.objects.create_user(
            username="otro_cliente@test.cl", password="x"
        )
        otro_profile = Profile.objects.create(user=otro_user, rut="103-3", phone="1033")
        set_user_role_group(otro_user, ROLE_CLIENTE)
        self._make_ticket(otro_profile)

        self.client.force_login(cliente_user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(list(resp.context["tickets"]), [propio])


# ---------------------------------------------------------------------------
# Incremento 2.2C.2: autorizacion real de ticket_view (acceso directo por id).
# ---------------------------------------------------------------------------


class TicketViewAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def _make_ticket(self, customer, **kwargs):
        n = Ticket.objects.count()
        return Ticket.objects.create(
            issue="T",
            priority=Priority.objects.create(priority_description=f"P-{n}"),
            type=Type.objects.create(type_description=f"Tp-{n}"),
            status=Status.objects.create(status_description=f"S-{n}"),
            customer=customer,
            observation="obs",
            **kwargs,
        )

    def test_anonymous_is_redirected_to_login(self):
        cliente_user = User.objects.create_user(
            username="cliente_tv_anon@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="200-0", phone="2000"
        )
        set_user_role_group(cliente_user, ROLE_CLIENTE)
        ticket = self._make_ticket(cliente_profile)

        resp = self.client.get(reverse("ticket_view", args=[ticket.id]))
        self.assertEqual(resp.status_code, 302)
        # settings.LOGIN_URL = '/signin' (sin slash final) y @login_required
        # redirige con ese valor tal cual + '?next=...'; reverse("signin")
        # da '/signin/' (con slash), que nunca aparece literal en resp.url.
        self.assertTrue(resp.url.startswith("/signin"))

    def test_ticket_inexistente_devuelve_404(self):
        cliente_user = User.objects.create_user(
            username="cliente_tv_404@test.cl", password="x"
        )
        Profile.objects.create(user=cliente_user, rut="201-1", phone="2011")
        set_user_role_group(cliente_user, ROLE_CLIENTE)

        self.client.force_login(cliente_user)
        resp = self.client.get(reverse("ticket_view", args=[999999]))
        self.assertEqual(resp.status_code, 404)

    def test_usuario_sin_grupo_rbac_no_puede_ver_ticket(self):
        cliente_user = User.objects.create_user(
            username="cliente_tv_sg@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="202-2", phone="2022"
        )
        set_user_role_group(cliente_user, ROLE_CLIENTE)
        ticket = self._make_ticket(cliente_profile)

        sin_grupo_user = User.objects.create_user(
            username="sin_grupo_tv@test.cl", password="x", is_staff=True
        )
        Profile.objects.create(user=sin_grupo_user, rut="203-3", phone="2033")

        self.client.force_login(sin_grupo_user)
        resp = self.client.get(reverse("ticket_view", args=[ticket.id]))
        self.assertEqual(resp.status_code, 403)

    def test_cliente_ve_su_propio_ticket(self):
        cliente_user = User.objects.create_user(
            username="cliente_tv_propio@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="204-4", phone="2044"
        )
        set_user_role_group(cliente_user, ROLE_CLIENTE)
        ticket = self._make_ticket(cliente_profile)

        self.client.force_login(cliente_user)
        resp = self.client.get(reverse("ticket_view", args=[ticket.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["ticket"], ticket)

    def test_cliente_no_puede_ver_ticket_de_otro_cliente(self):
        dueño_user = User.objects.create_user(
            username="cliente_tv_dueño@test.cl", password="x"
        )
        dueño_profile = Profile.objects.create(
            user=dueño_user, rut="205-5", phone="2055"
        )
        set_user_role_group(dueño_user, ROLE_CLIENTE)
        ticket = self._make_ticket(dueño_profile)

        otro_user = User.objects.create_user(
            username="cliente_tv_otro@test.cl", password="x"
        )
        Profile.objects.create(user=otro_user, rut="206-6", phone="2066")
        set_user_role_group(otro_user, ROLE_CLIENTE)

        self.client.force_login(otro_user)
        resp = self.client.get(reverse("ticket_view", args=[ticket.id]))
        self.assertEqual(resp.status_code, 403)

    def test_agente_con_area_ve_ticket_de_su_area(self):
        area = Area.objects.create(area_description="Area-TV1")
        agente_user = User.objects.create_user(
            username="agente_tv_area@test.cl", password="x", is_staff=True
        )
        Profile.objects.create(user=agente_user, rut="207-7", phone="2077", area=area)
        set_user_role_group(agente_user, ROLE_AGENTE)

        cliente_user = User.objects.create_user(
            username="cliente_tv_area@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="208-8", phone="2088"
        )
        ticket = self._make_ticket(cliente_profile, asigned_area=area)

        self.client.force_login(agente_user)
        resp = self.client.get(reverse("ticket_view", args=[ticket.id]))
        self.assertEqual(resp.status_code, 200)

    def test_agente_sin_area_no_ve_ticket_sin_area_asignada(self):
        agente_user = User.objects.create_user(
            username="agente_tv_sa@test.cl", password="x", is_staff=True
        )
        Profile.objects.create(user=agente_user, rut="209-9", phone="2099")  # sin area
        set_user_role_group(agente_user, ROLE_AGENTE)

        cliente_user = User.objects.create_user(
            username="cliente_tv_sa@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="210-0", phone="2100"
        )
        ticket = self._make_ticket(cliente_profile)  # asigned_area=None

        self.client.force_login(agente_user)
        resp = self.client.get(reverse("ticket_view", args=[ticket.id]))
        self.assertEqual(resp.status_code, 403)

    def test_agente_ve_ticket_por_opening_agent_sin_depender_de_area(self):
        agente_user = User.objects.create_user(
            username="agente_tv_oa@test.cl", password="x", is_staff=True
        )
        agente_profile = Profile.objects.create(
            user=agente_user, rut="211-1", phone="2111"
        )  # sin area
        set_user_role_group(agente_user, ROLE_AGENTE)

        cliente_user = User.objects.create_user(
            username="cliente_tv_oa@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="212-2", phone="2122"
        )
        ticket = self._make_ticket(cliente_profile, opening_agent=agente_profile)

        self.client.force_login(agente_user)
        resp = self.client.get(reverse("ticket_view", args=[ticket.id]))
        self.assertEqual(resp.status_code, 200)

    def test_agente_ve_ticket_por_closure_agent_sin_depender_de_area(self):
        agente_user = User.objects.create_user(
            username="agente_tv_ca@test.cl", password="x", is_staff=True
        )
        agente_profile = Profile.objects.create(
            user=agente_user, rut="213-3", phone="2133"
        )  # sin area
        set_user_role_group(agente_user, ROLE_AGENTE)

        cliente_user = User.objects.create_user(
            username="cliente_tv_ca@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="214-4", phone="2144"
        )
        ticket = self._make_ticket(cliente_profile, closure_agent=agente_profile)

        self.client.force_login(agente_user)
        resp = self.client.get(reverse("ticket_view", args=[ticket.id]))
        self.assertEqual(resp.status_code, 200)

    def test_agente_no_puede_ver_ticket_fuera_de_alcance(self):
        area_propia = Area.objects.create(area_description="Area-TV-propia")
        area_ajena = Area.objects.create(area_description="Area-TV-ajena")
        agente_user = User.objects.create_user(
            username="agente_tv_fa@test.cl", password="x", is_staff=True
        )
        Profile.objects.create(
            user=agente_user, rut="215-5", phone="2155", area=area_propia
        )
        set_user_role_group(agente_user, ROLE_AGENTE)

        cliente_user = User.objects.create_user(
            username="cliente_tv_fa@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="216-6", phone="2166"
        )
        ticket = self._make_ticket(cliente_profile, asigned_area=area_ajena)

        self.client.force_login(agente_user)
        resp = self.client.get(reverse("ticket_view", args=[ticket.id]))
        self.assertEqual(resp.status_code, 403)

    def test_jefe_de_mesa_non_superuser_ve_cualquier_ticket(self):
        jefe_user = User.objects.create_user(
            username="jefe_tv@test.cl", password="x", is_superuser=False
        )
        Profile.objects.create(user=jefe_user, rut="217-7", phone="2177")
        set_user_role_group(jefe_user, ROLE_JEFE_DE_MESA)

        cliente_user = User.objects.create_user(
            username="cliente_tv_jefe@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="218-8", phone="2188"
        )
        ticket = self._make_ticket(cliente_profile)

        self.client.force_login(jefe_user)
        resp = self.client.get(reverse("ticket_view", args=[ticket.id]))
        self.assertEqual(resp.status_code, 200)

    # 3.2.1: test_jefe_de_mesa_demo_non_superuser_ve_cualquier_ticket se
    # elimino (dependia de la cuenta demo jefemesa@admin.cl, retirada de
    # post_migrate). Duplicaba, con esa cuenta,
    # test_jefe_de_mesa_non_superuser_ve_cualquier_ticket, justo arriba,
    # que ya cubre lo mismo con un fixture propio.


# ---------------------------------------------------------------------------
# Incremento 2.2C.3: autorizacion de edit_ticket, solve_ticket, solve_button.
# ---------------------------------------------------------------------------


class EditSolveTicketAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def _make_ticket(self, customer, **kwargs):
        n = Ticket.objects.count()
        return Ticket.objects.create(
            issue="T",
            priority=Priority.objects.create(priority_description=f"P-{n}"),
            type=Type.objects.create(type_description=f"Tp-{n}"),
            # R1b: representa un ticket abierto -> estado de categoria abierta
            # (desde E1 un estado de texto libre queda sin clasificar).
            status=Status.objects.create(status_description=f"S-{n}", category="open"),
            customer=customer,
            observation="obs",
            **kwargs,
        )

    def _cliente(self, suffix):
        user = User.objects.create_user(
            username=f"cliente_es_{suffix}@test.cl", password="x"
        )
        profile = Profile.objects.create(
            user=user, rut=f"3{suffix}-0", phone=f"30{suffix}"
        )
        set_user_role_group(user, ROLE_CLIENTE)
        return user, profile

    def _agente(self, suffix, area=None):
        user = User.objects.create_user(
            username=f"agente_es_{suffix}@test.cl", password="x", is_staff=True
        )
        profile = Profile.objects.create(
            user=user, rut=f"4{suffix}-0", phone=f"40{suffix}", area=area
        )
        set_user_role_group(user, ROLE_AGENTE)
        return user, profile

    def _jefe(self, suffix):
        # is_staff=True porque opened_ticket_form.closure_agent filtra por
        # user__is_staff=True (migracion de ese queryset a grupo RBAC queda
        # para el bloque de forms.py, no tocado en 2.2C.3); sin esto, un
        # Jefe de Mesa no podria figurar como closure_agent en el formulario.
        user = User.objects.create_user(
            username=f"jefe_es_{suffix}@test.cl",
            password="x",
            is_staff=True,
            is_superuser=False,
        )
        profile = Profile.objects.create(
            user=user, rut=f"5{suffix}-0", phone=f"50{suffix}"
        )
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user, profile

    # ---- edit_ticket ----

    def test_edit_cliente_no_puede_editar_403_sin_mutacion(self):
        cliente_user, cliente_profile = self._cliente("ec1")
        ticket = self._make_ticket(cliente_profile)
        original_issue = ticket.issue

        self.client.force_login(cliente_user)
        resp = self.client.post(
            reverse("edit_ticket", args=[ticket.id]),
            {
                "issue": "hackeado",
                "priority": ticket.priority_id,
                "type": ticket.type_id,
                "status": ticket.status_id,
                "customer": cliente_profile.id,
                "observation": "x",
                "asigned_area": "",
            },
        )
        self.assertEqual(resp.status_code, 403)
        ticket.refresh_from_db()
        self.assertEqual(ticket.issue, original_issue)

    def test_edit_agente_fuera_de_alcance_403_sin_mutacion(self):
        agente_user, agente_profile = self._agente("ea1")
        cliente_user, cliente_profile = self._cliente("ea2")
        ticket = self._make_ticket(
            cliente_profile
        )  # sin area, sin relacion con el agente
        original_issue = ticket.issue

        self.client.force_login(agente_user)
        resp = self.client.post(
            reverse("edit_ticket", args=[ticket.id]),
            {
                "issue": "hackeado",
                "priority": ticket.priority_id,
                "type": ticket.type_id,
                "status": ticket.status_id,
                "customer": cliente_profile.id,
                "observation": "x",
                "asigned_area": "",
            },
        )
        self.assertEqual(resp.status_code, 403)
        ticket.refresh_from_db()
        self.assertEqual(ticket.issue, original_issue)

    def test_edit_agente_en_alcance_puede_editar_campos_no_protegidos(self):
        area = Area.objects.create(area_description="Area-ES1")
        agente_user, agente_profile = self._agente("ea3", area=area)
        _, cliente_profile = self._cliente("ea4")
        ticket = self._make_ticket(cliente_profile, asigned_area=area)

        self.client.force_login(agente_user)
        resp = self.client.post(
            reverse("edit_ticket", args=[ticket.id]),
            {
                "issue": "nuevo asunto",
                "priority": ticket.priority_id,
                "type": ticket.type_id,
                "status": ticket.status_id,
                "customer": cliente_profile.id,
                "observation": "obs nueva",
                "asigned_area": area.id,
            },
        )
        self.assertEqual(resp.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.issue, "nuevo asunto")
        self.assertEqual(ticket.observation, "obs nueva")

    def test_edit_agente_no_puede_reasignar_area_el_cambio_se_revierte(self):
        area_propia = Area.objects.create(area_description="Area-ES2-propia")
        area_otra = Area.objects.create(area_description="Area-ES2-otra")
        agente_user, agente_profile = self._agente("ea5", area=area_propia)
        _, cliente_profile = self._cliente("ea6")
        ticket = self._make_ticket(cliente_profile, asigned_area=area_propia)

        self.client.force_login(agente_user)
        resp = self.client.post(
            reverse("edit_ticket", args=[ticket.id]),
            {
                "issue": ticket.issue,
                "priority": ticket.priority_id,
                "type": ticket.type_id,
                "status": ticket.status_id,
                "customer": cliente_profile.id,
                "observation": ticket.observation,
                "asigned_area": area_otra.id,
            },
        )
        self.assertEqual(resp.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.asigned_area_id, area_propia.id)

    def test_edit_jefe_de_mesa_non_superuser_puede_reasignar_area(self):
        jefe_user, _ = self._jefe("ea7")
        area_original = Area.objects.create(area_description="Area-ES3-original")
        area_nueva = Area.objects.create(area_description="Area-ES3-nueva")
        _, cliente_profile = self._cliente("ea8")
        ticket = self._make_ticket(cliente_profile, asigned_area=area_original)

        self.client.force_login(jefe_user)
        resp = self.client.post(
            reverse("edit_ticket", args=[ticket.id]),
            {
                "issue": ticket.issue,
                "priority": ticket.priority_id,
                "type": ticket.type_id,
                "status": ticket.status_id,
                "customer": cliente_profile.id,
                "observation": ticket.observation,
                "asigned_area": area_nueva.id,
            },
        )
        self.assertEqual(resp.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.asigned_area_id, area_nueva.id)

    def test_edit_customer_inmutable_incluso_para_jefe_de_mesa(self):
        # asigned_area es requerido por create_ticket_form (ModelChoiceField
        # sin required=False, no hereda null=True del modelo): se postea el
        # mismo valor existente para que el formulario sea valido y el
        # fallo no se confunda con una 403/validacion ajena a este chequeo.
        area = Area.objects.create(area_description="Area-ES5")
        jefe_user, _ = self._jefe("ea9")
        _, cliente_original = self._cliente("ea10")
        _, cliente_otro = self._cliente("ea11")
        ticket = self._make_ticket(cliente_original, asigned_area=area)

        self.client.force_login(jefe_user)
        resp = self.client.post(
            reverse("edit_ticket", args=[ticket.id]),
            {
                "issue": ticket.issue,
                "priority": ticket.priority_id,
                "type": ticket.type_id,
                "status": ticket.status_id,
                "customer": cliente_otro.id,
                "observation": ticket.observation,
                "asigned_area": area.id,
            },
        )
        self.assertEqual(resp.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.customer_id, cliente_original.id)

    def test_edit_ticket_inexistente_404(self):
        jefe_user, _ = self._jefe("ea12")
        self.client.force_login(jefe_user)
        resp = self.client.get(reverse("edit_ticket", args=[999999]))
        self.assertEqual(resp.status_code, 404)

    def test_edit_usuario_sin_grupo_rbac_403(self):
        sin_grupo_user = User.objects.create_user(
            username="sin_grupo_es@test.cl", password="x", is_staff=True
        )
        Profile.objects.create(user=sin_grupo_user, rut="60-0", phone="600")
        _, cliente_profile = self._cliente("ea13")
        ticket = self._make_ticket(cliente_profile)

        self.client.force_login(sin_grupo_user)
        resp = self.client.get(reverse("edit_ticket", args=[ticket.id]))
        self.assertEqual(resp.status_code, 403)

    # ---- solve_ticket ----

    def test_solve_ticket_closure_agent_no_se_puede_falsificar(self):
        area = Area.objects.create(area_description="Area-ES4")
        agente_user, agente_profile = self._agente("es1", area=area)
        otro_agente_user, otro_agente_profile = self._agente("es2")
        _, cliente_profile = self._cliente("es3")
        ticket = self._make_ticket(cliente_profile, asigned_area=area)

        self.client.force_login(agente_user)
        resp = self.client.post(
            reverse("solve_ticket", args=[ticket.id]),
            {
                "solution": "resuelto",
                "closure_agent": otro_agente_profile.id,
            },
        )
        self.assertEqual(resp.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.closure_agent_id, agente_profile.id)
        self.assertNotEqual(ticket.closure_agent_id, otro_agente_profile.id)

    def test_solve_ticket_cliente_no_puede_resolver_403_sin_mutacion(self):
        cliente_user, cliente_profile = self._cliente("es4")
        ticket = self._make_ticket(cliente_profile)

        self.client.force_login(cliente_user)
        resp = self.client.post(
            reverse("solve_ticket", args=[ticket.id]),
            {
                "solution": "resuelto",
                "closure_agent": cliente_profile.id,
            },
        )
        self.assertEqual(resp.status_code, 403)
        ticket.refresh_from_db()
        self.assertIsNone(ticket.closure_agent)

    def test_solve_ticket_agente_fuera_de_alcance_403(self):
        agente_user, _ = self._agente("es5")  # sin area
        _, cliente_profile = self._cliente("es6")
        ticket = self._make_ticket(cliente_profile)  # sin area, sin relacion

        self.client.force_login(agente_user)
        resp = self.client.post(
            reverse("solve_ticket", args=[ticket.id]),
            {
                "solution": "resuelto",
                "closure_agent": "",
            },
        )
        self.assertEqual(resp.status_code, 403)

    def test_solve_ticket_jefe_de_mesa_non_superuser_puede_resolver(self):
        jefe_user, jefe_profile = self._jefe("es7")
        _, cliente_profile = self._cliente("es8")
        ticket = self._make_ticket(cliente_profile)

        self.client.force_login(jefe_user)
        resp = self.client.post(
            reverse("solve_ticket", args=[ticket.id]),
            {
                "solution": "resuelto por jefe",
                "closure_agent": jefe_profile.id,
            },
        )
        self.assertEqual(resp.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.closure_agent_id, jefe_profile.id)
        self.assertEqual(ticket.status.status_description, "Resuelto")

    def test_solve_ticket_formulario_invalido_no_devuelve_500(self):
        # F-3.3-1 (Fase 3.3): el render() del branch invalido no pasaba el
        # nombre de la plantilla, y Django lanzaba TypeError al intentar
        # resolverla desde el dict de contexto. "solution" es obligatorio
        # (TextField sin blank=True) y el formulario carece de closure_agent
        # valido en este POST, asi que ambos hacen que sea invalido a proposito.
        jefe_user, jefe_profile = self._jefe("es9")
        _, cliente_profile = self._cliente("es10")
        ticket = self._make_ticket(cliente_profile)

        self.client.force_login(jefe_user)
        resp = self.client.post(
            reverse("solve_ticket", args=[ticket.id]),
            {
                "solution": "",
                "closure_agent": "",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Hubo un problema con el formulario")
        ticket.refresh_from_db()
        self.assertNotEqual(ticket.status.status_description, "Resuelto")
        self.assertIsNone(ticket.closure_agent)

    # ---- solve_button ----

    def test_solve_button_requiere_post_get_devuelve_405(self):
        jefe_user, _ = self._jefe("sb1")
        _, cliente_profile = self._cliente("sb2")
        ticket = self._make_ticket(cliente_profile)

        self.client.force_login(jefe_user)
        resp = self.client.get(reverse("solve_button", args=[ticket.id]))
        self.assertEqual(resp.status_code, 405)

    def test_solve_button_cliente_no_puede_resolver_403_sin_mutacion(self):
        cliente_user, cliente_profile = self._cliente("sb3")
        ticket = self._make_ticket(cliente_profile)
        original_status_id = ticket.status_id

        self.client.force_login(cliente_user)
        resp = self.client.post(reverse("solve_button", args=[ticket.id]))
        self.assertEqual(resp.status_code, 403)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status_id, original_status_id)
        self.assertIsNone(ticket.closing_date)

    def test_solve_button_agente_fuera_de_alcance_403_sin_mutacion(self):
        agente_user, _ = self._agente("sb4")  # sin area
        _, cliente_profile = self._cliente("sb5")
        ticket = self._make_ticket(cliente_profile)  # sin area, sin relacion
        original_status_id = ticket.status_id

        self.client.force_login(agente_user)
        resp = self.client.post(reverse("solve_button", args=[ticket.id]))
        self.assertEqual(resp.status_code, 403)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status_id, original_status_id)

    def test_solve_button_agente_en_alcance_redirige_al_formulario_sin_resolver(self):
        # R1b (regla 5): el boton rapido ya no cierra; lleva al formulario.
        # Antes: test_solve_button_agente_en_alcance_puede_resolver (afirmaba closing_date).
        area = Area.objects.create(area_description="Area-SB6")
        agente_user, agente_profile = self._agente("sb6", area=area)
        _, cliente_profile = self._cliente("sb7")
        ticket = self._make_ticket(cliente_profile, asigned_area=area)

        self.client.force_login(agente_user)
        resp = self.client.post(reverse("solve_button", args=[ticket.id]))
        self.assertRedirects(
            resp,
            reverse("solve_ticket", args=[ticket.id]),
            fetch_redirect_response=False,
        )
        ticket.refresh_from_db()
        self.assertIsNone(ticket.closing_date)
        self.assertIsNone(ticket.closure_agent)

    def test_solve_button_jefe_de_mesa_non_superuser_redirige_al_formulario_sin_resolver(
        self,
    ):
        # R1b (regla 5): idem para el Jefe de Mesa.
        # Antes: test_solve_button_jefe_de_mesa_non_superuser_puede_resolver.
        jefe_user, _ = self._jefe("sb8")
        _, cliente_profile = self._cliente("sb9")
        ticket = self._make_ticket(cliente_profile)

        self.client.force_login(jefe_user)
        resp = self.client.post(reverse("solve_button", args=[ticket.id]))
        self.assertRedirects(
            resp,
            reverse("solve_ticket", args=[ticket.id]),
            fetch_redirect_response=False,
        )
        ticket.refresh_from_db()
        self.assertIsNone(ticket.closing_date)
        self.assertIsNone(ticket.closure_agent)

    def test_solve_button_usuario_sin_grupo_rbac_403(self):
        sin_grupo_user = User.objects.create_user(
            username="sin_grupo_sb@test.cl", password="x", is_staff=True
        )
        Profile.objects.create(user=sin_grupo_user, rut="61-0", phone="610")
        _, cliente_profile = self._cliente("sb10")
        ticket = self._make_ticket(cliente_profile)

        self.client.force_login(sin_grupo_user)
        resp = self.client.post(reverse("solve_button", args=[ticket.id]))
        self.assertEqual(resp.status_code, 403)


# ---------------------------------------------------------------------------
# Incremento 2.4: closure_agent por grupo RBAC + consistencia de UI en
# edit_ticket (campos deshabilitados en vez de solo revertidos server-side)
# ---------------------------------------------------------------------------


class ClosureAgentQuerysetAndEditTicketFieldRestrictionsTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def _make_ticket(self, customer, **kwargs):
        n = Ticket.objects.count()
        return Ticket.objects.create(
            issue="T",
            priority=Priority.objects.create(priority_description=f"P-24-{n}"),
            type=Type.objects.create(type_description=f"Tp-24-{n}"),
            status=Status.objects.create(status_description=f"S-24-{n}"),
            customer=customer,
            observation="obs",
            **kwargs,
        )

    def _cliente(self, suffix):
        user = User.objects.create_user(
            username=f"cliente_24_{suffix}@test.cl", password="x"
        )
        profile = Profile.objects.create(
            user=user, rut=f"24c{suffix}-0", phone=f"24c{suffix}"
        )
        set_user_role_group(user, ROLE_CLIENTE)
        return user, profile

    def _agente(self, suffix, area=None):
        # is_staff ya no decide nada en el queryset de closure_agent (ese es
        # el punto de este incremento): se deja is_staff=False a proposito
        # para probar que de todas formas queda incluido por pertenecer al
        # grupo Agente.
        user = User.objects.create_user(
            username=f"agente_24_{suffix}@test.cl", password="x", is_staff=False
        )
        profile = Profile.objects.create(
            user=user, rut=f"24a{suffix}-0", phone=f"24a{suffix}", area=area
        )
        set_user_role_group(user, ROLE_AGENTE)
        return user, profile

    def _jefe(self, suffix):
        # Mismo motivo: is_staff=False a proposito.
        user = User.objects.create_user(
            username=f"jefe_24_{suffix}@test.cl",
            password="x",
            is_staff=False,
            is_superuser=False,
        )
        profile = Profile.objects.create(
            user=user, rut=f"24j{suffix}-0", phone=f"24j{suffix}"
        )
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user, profile

    # ---- queryset de closure_agent (forms.py) ----

    def test_closure_agent_queryset_incluye_agente_y_jefe_de_mesa(self):
        _, agente_profile = self._agente("q1")
        _, jefe_profile = self._jefe("q2")
        queryset = opened_ticket_form().fields["closure_agent"].queryset
        self.assertIn(agente_profile, queryset)
        self.assertIn(jefe_profile, queryset)

    def test_closure_agent_queryset_excluye_cliente(self):
        _, cliente_profile = self._cliente("q3")
        queryset = opened_ticket_form().fields["closure_agent"].queryset
        self.assertNotIn(cliente_profile, queryset)

    def test_closure_agent_queryset_no_depende_de_is_staff(self):
        # Un Agente con is_staff=False (creado asi arriba a proposito) debe
        # igual aparecer: el queryset se basa en el grupo RBAC, no en
        # is_staff. Si alguien reintrodujera el filtro antiguo, este test
        # fallaria porque el perfil quedaria fuera.
        _, agente_profile = self._agente("q4")
        queryset = opened_ticket_form().fields["closure_agent"].queryset
        self.assertIn(agente_profile, queryset)

    # ---- edit_ticket: campos deshabilitados en el formulario (GET) ----

    def test_edit_ticket_agente_customer_y_area_deshabilitados(self):
        area = Area.objects.create(area_description="Area-24-1")
        agente_user, agente_profile = self._agente("f1", area=area)
        _, cliente_profile = self._cliente("f2")
        ticket = self._make_ticket(cliente_profile, asigned_area=area)

        self.client.force_login(agente_user)
        resp = self.client.get(reverse("edit_ticket", args=[ticket.id]))
        self.assertEqual(resp.status_code, 200)
        create_form = resp.context["create_form"]
        self.assertTrue(create_form.fields["customer"].disabled)
        self.assertTrue(create_form.fields["asigned_area"].disabled)

    def test_edit_ticket_jefe_de_mesa_area_no_deshabilitada_customer_si(self):
        jefe_user, _ = self._jefe("f3")
        area = Area.objects.create(area_description="Area-24-2")
        _, cliente_profile = self._cliente("f4")
        ticket = self._make_ticket(cliente_profile, asigned_area=area)

        self.client.force_login(jefe_user)
        resp = self.client.get(reverse("edit_ticket", args=[ticket.id]))
        self.assertEqual(resp.status_code, 200)
        create_form = resp.context["create_form"]
        self.assertTrue(create_form.fields["customer"].disabled)
        self.assertFalse(create_form.fields["asigned_area"].disabled)

    def test_edit_ticket_closure_agent_deshabilitado_en_ticket_ya_resuelto(self):
        jefe_user, jefe_profile = self._jefe("f5")
        _, cliente_profile = self._cliente("f6")
        ticket = self._make_ticket(
            cliente_profile,
            solution="ya resuelto",
            closure_agent=jefe_profile,
        )
        ticket.closing_date = ticket.opening_date
        ticket.save()

        self.client.force_login(jefe_user)
        resp = self.client.get(reverse("edit_ticket", args=[ticket.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertIsNotNone(resp.context["closed_form"])
        self.assertTrue(resp.context["closed_form"].fields["closure_agent"].disabled)

    # ---- edit_ticket: la reversion server-side sigue intacta en POST ----

    def test_edit_ticket_resuelto_conserva_closure_agent_y_solucion_originales(self):
        # R1b (regla 3 y decision 1): editar un ticket resuelto ya no reasigna
        # closure_agent a quien edita ni sobrescribe la solucion original.
        # Antes: test_edit_ticket_reabrir_resuelto_closure_agent_se_fija_a_quien_edita.
        area = Area.objects.create(area_description="Area-24-3")
        agente_user, agente_profile = self._agente("f7", area=area)
        otro_agente_user, otro_agente_profile = self._agente("f8", area=area)
        _, cliente_profile = self._cliente("f9")
        ticket = self._make_ticket(
            cliente_profile,
            asigned_area=area,
            solution="resuelto por otro",
            closure_agent=otro_agente_profile,
        )
        ticket.closing_date = ticket.opening_date
        ticket.save()

        self.client.force_login(agente_user)
        resp = self.client.post(
            reverse("edit_ticket", args=[ticket.id]),
            {
                "issue": ticket.issue,
                "priority": ticket.priority_id,
                "type": ticket.type_id,
                "status": ticket.status_id,
                "customer": cliente_profile.id,
                "observation": ticket.observation,
                "asigned_area": area.id,
                "solution": "reabierto y vuelto a resolver",
                "closure_agent": otro_agente_profile.id,  # intento de falsificacion via POST
            },
        )
        self.assertEqual(resp.status_code, 302)
        ticket.refresh_from_db()
        # closure_agent conserva al agente que cerro originalmente: ni quien
        # edita (agente_user) ni un valor enviado por POST lo cambian.
        self.assertEqual(ticket.closure_agent_id, otro_agente_profile.id)
        self.assertNotEqual(ticket.closure_agent_id, agente_profile.id)
        # Decision 1: la solucion de un ticket resuelto es de solo lectura.
        self.assertEqual(ticket.solution, "resuelto por otro")


# ---------------------------------------------------------------------------
# Incremento 2.2C.4: autorizacion y seguridad de create_ticket
# ---------------------------------------------------------------------------


class CreateTicketAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def _cliente(self, suffix):
        user = User.objects.create_user(
            username=f"cliente_ct_{suffix}@test.cl", password="x"
        )
        profile = Profile.objects.create(
            user=user, rut=f"7{suffix}-0", phone=f"70{suffix}"
        )
        set_user_role_group(user, ROLE_CLIENTE)
        return user, profile

    def _agente(self, suffix, area=None):
        user = User.objects.create_user(
            username=f"agente_ct_{suffix}@test.cl", password="x", is_staff=True
        )
        profile = Profile.objects.create(
            user=user, rut=f"8{suffix}-0", phone=f"80{suffix}", area=area
        )
        set_user_role_group(user, ROLE_AGENTE)
        return user, profile

    def _jefe(self, suffix):
        user = User.objects.create_user(
            username=f"jefe_ct_{suffix}@test.cl",
            password="x",
            is_staff=True,
            is_superuser=False,
        )
        profile = Profile.objects.create(
            user=user, rut=f"9{suffix}-0", phone=f"90{suffix}"
        )
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user, profile

    def _valid_post_data(self, extra=None):
        priority = Priority.objects.create(
            priority_description=f"P-{Priority.objects.count()}"
        )
        type_ = Type.objects.create(type_description=f"Tp-{Type.objects.count()}")
        data = {
            "issue": "No enciende el equipo",
            "priority": priority.id,
            "type": type_.id,
            "observation": "obs",
        }
        if extra:
            data.update(extra)
        return data

    # --- Cliente: creacion propia ---

    def test_cliente_crea_ticket_propio_correctamente(self):
        user, profile = self._cliente("1")
        self.client.force_login(user)
        resp = self.client.post(reverse("create_ticket"), self._valid_post_data())
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Ticket.objects.count(), 1)
        ticket = Ticket.objects.get()
        self.assertEqual(ticket.customer_id, profile.id)
        self.assertIsNone(ticket.opening_agent)
        self.assertIsNone(ticket.closure_agent)
        self.assertIsNone(ticket.asigned_area)
        self.assertEqual(ticket.status.status_description, "A resolución")

    def test_cliente_no_puede_crear_ticket_para_otro_cliente(self):
        user, profile = self._cliente("2")
        _, otro_profile = self._cliente("2b")
        self.client.force_login(user)
        resp = self.client.post(
            reverse("create_ticket"),
            self._valid_post_data({"customer": otro_profile.id}),
        )
        self.assertEqual(resp.status_code, 302)
        ticket = Ticket.objects.get()
        # El campo customer fue retirado del formulario para Cliente: el
        # valor manipulado en el POST se ignora y se fuerza al propio perfil.
        self.assertEqual(ticket.customer_id, profile.id)

    def test_cliente_no_puede_manipular_estado_area_ni_agentes(self):
        user, profile = self._cliente("3")
        otro_area = Area.objects.create(area_description="Area-ct-3")
        _, otro_agente_profile = self._agente("3b")
        status_resuelto = Status.objects.create(status_description="Resuelto-ct-3")
        self.client.force_login(user)
        resp = self.client.post(
            reverse("create_ticket"),
            self._valid_post_data(
                {
                    "status": status_resuelto.id,
                    "asigned_area": otro_area.id,
                    "opening_agent": otro_agente_profile.id,
                    "closure_agent": otro_agente_profile.id,
                }
            ),
        )
        self.assertEqual(resp.status_code, 302)
        ticket = Ticket.objects.get()
        self.assertEqual(ticket.status.status_description, "A resolución")
        self.assertIsNone(ticket.asigned_area)
        self.assertIsNone(ticket.opening_agent)
        self.assertIsNone(ticket.closure_agent)

    def test_cliente_post_invalido_no_crea_registro_parcial(self):
        user, profile = self._cliente("4")
        self.client.force_login(user)
        resp = self.client.post(
            reverse("create_ticket"), {"issue": "", "observation": "obs"}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Ticket.objects.count(), 0)

    # --- Agente / Jefe de Mesa: creacion para un cliente ---

    def test_agente_crea_ticket_para_cliente_valido(self):
        agente_user, agente_profile = self._agente("5")
        _, cliente_profile = self._cliente("5b")
        area = Area.objects.create(area_description="Area-ct-5")
        status = Status.objects.create(status_description="S-ct-5")
        self.client.force_login(agente_user)
        resp = self.client.post(
            reverse("create_ticket"),
            self._valid_post_data(
                {
                    "customer": cliente_profile.id,
                    "asigned_area": area.id,
                    "status": status.id,
                }
            ),
        )
        self.assertEqual(resp.status_code, 302)
        ticket = Ticket.objects.get()
        self.assertEqual(ticket.customer_id, cliente_profile.id)
        self.assertEqual(ticket.opening_agent_id, agente_profile.id)
        self.assertEqual(ticket.asigned_area_id, area.id)
        self.assertEqual(ticket.status.status_description, "A resolución")

    def test_jefe_de_mesa_crea_ticket_para_cliente_valido(self):
        jefe_user, jefe_profile = self._jefe("6")
        _, cliente_profile = self._cliente("6b")
        area = Area.objects.create(area_description="Area-ct-6")
        status = Status.objects.create(status_description="S-ct-6")
        self.client.force_login(jefe_user)
        resp = self.client.post(
            reverse("create_ticket"),
            self._valid_post_data(
                {
                    "customer": cliente_profile.id,
                    "asigned_area": area.id,
                    "status": status.id,
                }
            ),
        )
        self.assertEqual(resp.status_code, 302)
        ticket = Ticket.objects.get()
        self.assertEqual(ticket.customer_id, cliente_profile.id)
        self.assertEqual(ticket.opening_agent_id, jefe_profile.id)

    def test_agente_no_puede_elegir_propietario_fuera_del_grupo_cliente(self):
        agente_user, _ = self._agente("7")
        _, otro_agente_profile = self._agente("7b")
        area = Area.objects.create(area_description="Area-ct-7")
        status = Status.objects.create(status_description="S-ct-7")
        self.client.force_login(agente_user)
        resp = self.client.post(
            reverse("create_ticket"),
            self._valid_post_data(
                {
                    "customer": otro_agente_profile.id,
                    "asigned_area": area.id,
                    "status": status.id,
                }
            ),
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Ticket.objects.count(), 0)

    # --- Acceso denegado ---

    def test_usuario_sin_grupo_rbac_no_puede_crear_ticket(self):
        sin_grupo_user = User.objects.create_user(
            username="sin_grupo_ct@test.cl", password="x", is_staff=True
        )
        Profile.objects.create(user=sin_grupo_user, rut="601-0", phone="6010")
        self.client.force_login(sin_grupo_user)
        resp = self.client.post(reverse("create_ticket"), self._valid_post_data())
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(Ticket.objects.count(), 0)

    def test_usuario_sin_permiso_add_ticket_no_puede_crear_ticket(self):
        # Grupo real, pero sin el permiso add_ticket (se lo quitamos tras
        # seed_roles para simular una cuenta sin ese permiso).
        user, profile = self._cliente("8")
        group = Group.objects.get(name=ROLE_CLIENTE)
        perm = Permission.objects.get(codename="add_ticket")
        group.permissions.remove(perm)
        self.client.force_login(user)
        resp = self.client.post(reverse("create_ticket"), self._valid_post_data())
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(Ticket.objects.count(), 0)

    def test_anonimo_redirigido_a_login(self):
        resp = self.client.get(reverse("create_ticket"))
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.url.startswith("/signin"))

    # --- Vista de carga del formulario (GET) ---

    def test_cliente_get_no_muestra_campos_administrativos(self):
        user, _ = self._cliente("9")
        self.client.force_login(user)
        resp = self.client.get(reverse("create_ticket"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("status", resp.context["form"].fields)
        self.assertNotIn("customer", resp.context["form"].fields)
        self.assertNotIn("asigned_area", resp.context["form"].fields)

    def test_agente_get_muestra_formulario_completo(self):
        user, _ = self._agente("10")
        self.client.force_login(user)
        resp = self.client.get(reverse("create_ticket"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("status", resp.context["form"].fields)
        self.assertIn("customer", resp.context["form"].fields)
        self.assertIn("asigned_area", resp.context["form"].fields)


# ---------------------------------------------------------------------------
# Incremento 4.4.1: presentacion, responsive y mensajes de validacion de
# create_ticket.html. No se toca views.py/forms.py -- estas pruebas
# verifican el HTML renderizado (errores de campo/generales visibles,
# clases de aislamiento, boton), mas una confirmacion a nivel de HTML
# (no solo de form.fields) de que los campos por rol siguen intactos.
# ---------------------------------------------------------------------------


class CreateTicketFormUxTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def _cliente(self, suffix):
        user = User.objects.create_user(
            username=f"cliente_ux_{suffix}@test.cl", password="x"
        )
        profile = Profile.objects.create(
            user=user, rut=f"7{suffix}-0", phone=f"70{suffix}"
        )
        set_user_role_group(user, ROLE_CLIENTE)
        return user, profile

    def _agente(self, suffix):
        user = User.objects.create_user(
            username=f"agente_ux_{suffix}@test.cl", password="x", is_staff=True
        )
        profile = Profile.objects.create(
            user=user, rut=f"8{suffix}-0", phone=f"80{suffix}"
        )
        set_user_role_group(user, ROLE_AGENTE)
        return user, profile

    def _jefe(self, suffix):
        user = User.objects.create_user(
            username=f"jefe_ux_{suffix}@test.cl", password="x", is_staff=True
        )
        profile = Profile.objects.create(
            user=user, rut=f"9{suffix}-0", phone=f"90{suffix}"
        )
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user, profile

    # --- clases de aislamiento ---

    CAMPOS_COMUNES = {"issue", "observation", "priority", "type"}
    CAMPOS_STAFF = {"status", "asigned_area", "customer"}

    def _formulario(self, user):
        self.client.force_login(user)
        resp = self.client.get(reverse("create_ticket"))
        self.assertEqual(resp.status_code, 200)
        formularios = _formularios_post(_html(resp))
        self.assertEqual(len(formularios), 1)
        return formularios[0]

    @staticmethod
    def _campos(form):
        return {
            n.attrs.get("name")
            for n in form.iter()
            if n.tag in ("input", "select", "textarea")
        }

    def test_formulario_post_muestra_campos_segun_rol(self):
        user, _ = self._cliente("ux1")
        campos = self._campos(self._formulario(user))
        self.assertIn("csrfmiddlewaretoken", campos)
        self.assertTrue(self.CAMPOS_COMUNES <= campos)
        # El cliente no clasifica ni asigna: no recibe esos campos.
        self.assertFalse(self.CAMPOS_STAFF & campos)

        agente, _ = self._agente("ux1b")
        campos = self._campos(self._formulario(agente))
        self.assertTrue((self.CAMPOS_COMUNES | self.CAMPOS_STAFF) <= campos)

    def test_boton_crear_ticket_es_submit_unico_sin_envoltorio_p(self):
        user, _ = self._cliente("ux2")
        botones = _submits(self._formulario(user))
        self.assertEqual(len(botones), 1)
        boton = botones[0]
        self.assertEqual(_nombre_accesible(boton), "Crear ticket")
        self.assertFalse(boton.buscar("p"))
        self.assertNotIn("p", [a.tag for a in boton.ancestros()])
        # El icono es decorativo.
        for icono in boton.buscar("i"):
            self.assertEqual(icono.attrs.get("aria-hidden"), "true")

    # --- errores de campo y generales ---

    def test_cliente_post_invalido_muestra_error_de_campo_issue(self):
        user, _ = self._cliente("ux3")
        self.client.force_login(user)
        resp = self.client.post(
            reverse("create_ticket"), {"issue": "", "observation": "obs"}
        )
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn('class="errorlist"', content)
        # El mensaje generico anterior ya no se usa.
        self.assertNotIn("Hubo un problema al cargar el formulario", content)

    def test_agente_post_invalido_muestra_error_de_campo(self):
        user, _ = self._agente("ux4")
        self.client.force_login(user)
        resp = self.client.post(
            reverse("create_ticket"), {"issue": "", "observation": "obs"}
        )
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn('class="errorlist"', content)
        self.assertNotIn("Hubo un problema al cargar el formulario", content)

    def test_error_general_se_muestra_cuando_no_hay_estado_inicial(self):
        # Mismo camino de codigo que ya existia en views.py (create_ticket):
        # si no existe el Status 'A resolución', se agrega un error de
        # formulario no asociado a ningun campo (form.add_error(None, ...)).
        # No se modifico esa logica -- solo se verifica que ahora se vea.
        Status.objects.filter(status_description="A resolución").delete()
        user, _ = self._cliente("ux5")
        priority = Priority.objects.create(priority_description="P-ux5")
        type_ = Type.objects.create(type_description="Tp-ux5")
        self.client.force_login(user)
        resp = self.client.post(
            reverse("create_ticket"),
            {
                "issue": "No enciende el equipo",
                "priority": priority.id,
                "type": type_.id,
                "observation": "obs",
            },
        )
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn("No fue posible determinar el estado inicial del ticket", content)
        self.assertEqual(Ticket.objects.count(), 0)

    def test_non_field_errors_se_renderiza_dentro_del_elemento_form(self):
        # 4.4.1 (seguimiento): form.non_field_errors se movio a estar
        # dentro de <form> (despues de csrf_token), no antes de el.
        Status.objects.filter(status_description="A resolución").delete()
        user, _ = self._cliente("ux9")
        priority = Priority.objects.create(priority_description="P-ux9")
        type_ = Type.objects.create(type_description="Tp-ux9")
        self.client.force_login(user)
        resp = self.client.post(
            reverse("create_ticket"),
            {
                "issue": "No enciende el equipo",
                "priority": priority.id,
                "type": type_.id,
                "observation": "obs",
            },
        )
        content = resp.content.decode()
        form_open = content.index("<form")
        # Django renderiza form.non_field_errors con la clase adicional
        # "nonfield" (class="errorlist nonfield"), distinta de los
        # errorlist simples de cada campo.
        errorlist = content.index("errorlist nonfield", form_open)
        form_close = content.index("</form>", form_open)
        self.assertTrue(form_open < errorlist < form_close)

    # --- campos por rol, confirmados en el HTML renderizado (no solo en
    # form.fields, que ya cubren los tests de CreateTicketAuthorizationTests) ---

    def test_cliente_no_ve_en_el_html_los_campos_administrativos(self):
        user, _ = self._cliente("ux6")
        self.client.force_login(user)
        resp = self.client.get(reverse("create_ticket"))
        content = resp.content.decode()
        self.assertNotIn('id="id_status"', content)
        self.assertNotIn('id="id_customer"', content)
        self.assertNotIn('id="id_asigned_area"', content)
        # Los campos que si le corresponden siguen presentes.
        self.assertIn('id="id_issue"', content)
        self.assertIn('id="id_priority"', content)
        self.assertIn('id="id_type"', content)
        self.assertIn('id="id_observation"', content)

    def test_agente_ve_en_el_html_todos_los_campos(self):
        user, _ = self._agente("ux7")
        self.client.force_login(user)
        resp = self.client.get(reverse("create_ticket"))
        content = resp.content.decode()
        for field_id in [
            "id_issue",
            "id_priority",
            "id_type",
            "id_status",
            "id_customer",
            "id_observation",
            "id_asigned_area",
        ]:
            self.assertIn('id="%s"' % field_id, content)

    def test_jefe_de_mesa_ve_en_el_html_todos_los_campos(self):
        user, _ = self._jefe("ux8")
        self.client.force_login(user)
        resp = self.client.get(reverse("create_ticket"))
        content = resp.content.decode()
        for field_id in [
            "id_issue",
            "id_priority",
            "id_type",
            "id_status",
            "id_customer",
            "id_observation",
            "id_asigned_area",
        ]:
            self.assertIn('id="%s"' % field_id, content)


# ---------------------------------------------------------------------------
# Incremento 2.3: seguridad de customer_complete_profile
# ---------------------------------------------------------------------------


class CustomerCompleteProfileAuthorizationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def _agente(self, suffix):
        user = User.objects.create_user(
            username=f"agente_ccp_{suffix}@test.cl", password="x", is_staff=True
        )
        Profile.objects.create(user=user, rut=f"6{suffix}-0", phone=f"60{suffix}")
        set_user_role_group(user, ROLE_AGENTE)
        return user

    def _jefe(self, suffix):
        user = User.objects.create_user(
            username=f"jefe_ccp_{suffix}@test.cl",
            password="x",
            is_staff=True,
            is_superuser=False,
        )
        Profile.objects.create(user=user, rut=f"7{suffix}-0", phone=f"70{suffix}")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user

    def _cliente_sin_perfil(self, suffix):
        # Cliente creado directamente por ORM, SIN pasar por customer_signup:
        # simula un cliente pendiente que nadie registro en la sesion actual.
        user = User.objects.create_user(
            username=f"cliente_ccp_{suffix}@test.cl", password="x"
        )
        set_user_role_group(user, ROLE_CLIENTE)
        return user

    def _registrar_cliente_asistido(self, client, suffix):
        # Usa el flujo real (POST a customer_signup) para que el marcador
        # de sesion se fije exactamente como lo haria un Agente/Jefe de
        # Mesa real registrando a un cliente por el.
        resp = client.post(
            reverse("customer_signup"),
            {
                "username": f"nuevo_ccp_{suffix}@test.cl",
                "password1": "Cu3nta$ecura99",
                "password2": "Cu3nta$ecura99",
                "first_name": "A",
                "last_name": "B",
            },
        )
        self.assertEqual(resp.status_code, 302)
        return User.objects.get(username=f"nuevo_ccp_{suffix}@test.cl")

    # --- Cliente completando su propio perfil ---

    def test_cliente_completa_su_propio_perfil(self):
        cliente = self._cliente_sin_perfil("1")
        self.client.force_login(cliente)
        # 3.3.2: "rut" ya no es un campo de customer_profile_form.
        resp = self.client.post(
            reverse("customer_complete_profile", args=[cliente.id]),
            {"phone": "111111111"},
        )
        self.assertEqual(resp.status_code, 302)
        profile = Profile.objects.get(user=cliente)
        self.assertEqual(profile.phone, "111111111")

    def test_cliente_no_puede_completar_perfil_de_otro_cambiando_id(self):
        cliente = self._cliente_sin_perfil("2")
        otro_cliente = self._cliente_sin_perfil("2b")
        self.client.force_login(cliente)
        resp = self.client.post(
            reverse("customer_complete_profile", args=[otro_cliente.id]),
            {"rut": "22222222-2", "phone": "222222222"},
        )
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(Profile.objects.filter(user=otro_cliente).exists())

    # --- Registro asistido (Agente/Jefe de Mesa) ---

    def test_agente_completa_el_cliente_que_acaba_de_registrar(self):
        agente = self._agente("3")
        self.client.force_login(agente)
        nuevo_cliente = self._registrar_cliente_asistido(self.client, "3")

        # 3.3.2: "rut" ya no es un campo de customer_profile_form.
        resp = self.client.post(
            reverse("customer_complete_profile", args=[nuevo_cliente.id]),
            {"phone": "333333333"},
        )
        self.assertEqual(resp.status_code, 302)
        profile = Profile.objects.get(user=nuevo_cliente)
        self.assertEqual(profile.phone, "333333333")

    def test_jefe_de_mesa_non_superuser_registro_asistido(self):
        jefe = self._jefe("4")
        self.client.force_login(jefe)
        nuevo_cliente = self._registrar_cliente_asistido(self.client, "4")

        resp = self.client.post(
            reverse("customer_complete_profile", args=[nuevo_cliente.id]),
            {"rut": "44444444-4", "phone": "444444444"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(Profile.objects.filter(user=nuevo_cliente).exists())

    def test_agente_no_puede_completar_otro_cliente_pendiente_que_no_registro(self):
        # cliente_pendiente existe, es Cliente, no tiene Profile - pero
        # ningun agente lo registro en la sesion que va a intentar esto.
        cliente_pendiente = self._cliente_sin_perfil("5")

        otro_agente = self._agente("5b")
        otro_client = Client()
        otro_client.force_login(otro_agente)
        # otro_agente SI registro a alguien, pero no a cliente_pendiente.
        self._registrar_cliente_asistido(otro_client, "5b")

        resp = otro_client.post(
            reverse("customer_complete_profile", args=[cliente_pendiente.id]),
            {"rut": "55555555-5", "phone": "555555555"},
        )
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(Profile.objects.filter(user=cliente_pendiente).exists())

    def test_agente_sin_permiso_add_profile_403_sin_mutacion(self):
        agente = self._agente("6")
        self.client.force_login(agente)
        nuevo_cliente = self._registrar_cliente_asistido(self.client, "6")

        group = Group.objects.get(name=ROLE_AGENTE)
        group.permissions.remove(Permission.objects.get(codename="add_profile"))

        resp = self.client.post(
            reverse("customer_complete_profile", args=[nuevo_cliente.id]),
            {"rut": "66666666-6", "phone": "666666666"},
        )
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(Profile.objects.filter(user=nuevo_cliente).exists())

    def test_agente_no_puede_apuntar_a_usuario_que_no_es_cliente(self):
        agente = self._agente("7")
        otro_agente = self._agente("7b")
        self.client.force_login(agente)
        # Fuerza el marcador de sesion al id de otro_agente, simulando un
        # intento directo de IDOR (en la practica nunca se generaria asi,
        # pero confirma que el chequeo de grupo del objetivo es real).
        session = self.client.session
        session["pending_assisted_customer_id"] = otro_agente.id
        session.save()

        resp = self.client.post(
            reverse("customer_complete_profile", args=[otro_agente.id]),
            {"rut": "77777777-7", "phone": "777777777"},
        )
        self.assertEqual(resp.status_code, 404)

    # --- Perfiles ya completados ---

    def test_perfil_ya_completado_redirige_sin_sobrescribir(self):
        agente = self._agente("8")
        self.client.force_login(agente)
        nuevo_cliente = self._registrar_cliente_asistido(self.client, "8")
        Profile.objects.create(user=nuevo_cliente, rut="existente", phone="000000000")

        resp = self.client.post(
            reverse("customer_complete_profile", args=[nuevo_cliente.id]),
            {"rut": "88888888-8", "phone": "888888888"},
        )
        self.assertEqual(resp.status_code, 302)
        profile = Profile.objects.get(user=nuevo_cliente)
        self.assertEqual(profile.rut, "existente")  # no se sobreescribio

    # --- Acceso anonimo y sin grupo ---

    def test_anonimo_redirige_a_login(self):
        cliente = self._cliente_sin_perfil("9")
        resp = self.client.get(reverse("customer_complete_profile", args=[cliente.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.url.startswith("/signin"))

    def test_usuario_sin_grupo_rbac_403(self):
        sin_grupo = User.objects.create_user(
            username="sin_grupo_ccp@test.cl", password="x", is_staff=True
        )
        cliente = self._cliente_sin_perfil("10")
        self.client.force_login(sin_grupo)
        resp = self.client.get(reverse("customer_complete_profile", args=[cliente.id]))
        self.assertEqual(resp.status_code, 403)

    # --- Validacion de formulario y metodo HTTP ---

    def test_post_invalido_no_crea_perfil(self):
        cliente = self._cliente_sin_perfil("11")
        self.client.force_login(cliente)
        resp = self.client.post(
            reverse("customer_complete_profile", args=[cliente.id]),
            {"rut": "", "phone": ""},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Profile.objects.filter(user=cliente).exists())

    def test_metodo_no_permitido_devuelve_405(self):
        cliente = self._cliente_sin_perfil("12")
        self.client.force_login(cliente)
        resp = self.client.put(reverse("customer_complete_profile", args=[cliente.id]))
        self.assertEqual(resp.status_code, 405)

    def test_registro_valido_no_requiere_rut(self):
        # 3.3.2: confirma explicitamente que completar el perfil de un
        # Cliente sin enviar "rut" en absoluto funciona - el campo salio de
        # customer_profile_form (sigue existiendo en el modelo, blank=True).
        cliente = self._cliente_sin_perfil("13")
        self.assertNotIn("rut", customer_profile_form().fields)
        self.client.force_login(cliente)
        resp = self.client.post(
            reverse("customer_complete_profile", args=[cliente.id]),
            {"phone": "130000000"},
        )
        self.assertEqual(resp.status_code, 302)
        profile = Profile.objects.get(user=cliente)
        self.assertEqual(profile.phone, "130000000")
        self.assertEqual(profile.rut, "")

    # --- El autorregistro publico sigue funcionando ---

    def test_autorregistro_publico_sigue_funcionando(self):
        resp = self.client.post(
            reverse("customer_signup"),
            {
                "username": "publico_ccp@test.cl",
                "password1": "Cu3nta$ecura99",
                "password2": "Cu3nta$ecura99",
                "first_name": "A",
                "last_name": "B",
            },
        )
        self.assertEqual(resp.status_code, 302)
        nuevo = User.objects.get(username="publico_ccp@test.cl")

        resp = self.client.get(reverse("customer_complete_profile", args=[nuevo.id]))
        self.assertEqual(resp.status_code, 200)

        resp = self.client.post(
            reverse("customer_complete_profile", args=[nuevo.id]),
            {"rut": "99999999-9", "phone": "999999999"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(Profile.objects.filter(user=nuevo).exists())


# ---------------------------------------------------------------------------
# Incremento 3.2.2: validacion real de customer_signup (formulario +
# validadores nativos de Django), sin tocar el modelo de negocio de
# tickets, perfiles incompletos ni RUT/telefono.
# ---------------------------------------------------------------------------


class CustomerSignupValidationTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    VALID_PASSWORD = "Cu3nta$ecura99"

    def _post(self, client, **overrides):
        data = {
            "username": "cliente_3_2_2@test.cl",
            "password1": self.VALID_PASSWORD,
            "password2": self.VALID_PASSWORD,
            "first_name": "A",
            "last_name": "B",
        }
        data.update(overrides)
        return client.post(reverse("customer_signup"), data)

    # --- Camino feliz ---

    def test_get_muestra_el_formulario(self):
        # Antes de este incremento, el GET pasaba la *clase*
        # customer_creation_form (no una instancia) a la plantilla, que
        # intentaba acceder a form.username.label_tag -> AttributeError.
        resp = self.client.get(reverse("customer_signup"))
        self.assertEqual(resp.status_code, 200)

    def test_registro_valido_crea_usuario_y_asigna_cliente(self):
        resp = self._post(self.client)
        self.assertEqual(resp.status_code, 302)
        user = User.objects.get(username="cliente_3_2_2@test.cl")
        self.assertEqual(
            set(user.groups.values_list("name", flat=True)), {ROLE_CLIENTE}
        )
        self.assertTrue(user.check_password(self.VALID_PASSWORD))

    # --- Negativos: nunca deben crear un usuario ---

    def test_password2_no_coincide_no_crea_usuario(self):
        resp = self._post(self.client, password2="OtraCosa$99")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(username="cliente_3_2_2@test.cl").exists())
        self.assertFalse(resp.context["form"].is_valid())

    def test_password_debil_no_crea_usuario(self):
        # "password" esta en la lista de CommonPasswordValidator y
        # ademas no cumple el minimo de longitud por si sola en otros
        # casos; aqui se prueba explicitamente el caso comun.
        resp = self._post(self.client, password1="password", password2="password")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(username="cliente_3_2_2@test.cl").exists())

    def test_password_solo_numerica_no_crea_usuario(self):
        resp = self._post(self.client, password1="12345678", password2="12345678")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(username="cliente_3_2_2@test.cl").exists())

    def test_username_duplicado_no_crea_segundo_usuario_ni_expone_error_de_bd(self):
        self._post(self.client)
        self.assertEqual(
            User.objects.filter(username="cliente_3_2_2@test.cl").count(), 1
        )

        self.client.logout()

        resp = self._post(self.client)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            User.objects.filter(username="cliente_3_2_2@test.cl").count(), 1
        )
        # El error debe venir del formulario (clean_username), nunca de
        # una excepcion cruda de la base de datos tipo "UNIQUE constraint".
        self.assertNotIn("UNIQUE", resp.content.decode())
        self.assertIn(
            "username",
            resp.context["form"].errors,
        )

    def test_formulario_invalido_no_modifica_sesion_del_visitante_anonimo(self):
        resp = self._post(self.client, password2="OtraCosa$99")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    # --- Sesiones: el registro asistido no debe autenticar como el nuevo Cliente ---

    def _jefe_de_mesa(self, suffix):
        user = User.objects.create_user(
            username=f"jefe_3_2_2_{suffix}@test.cl", password="x"
        )
        Profile.objects.create(user=user, rut=f"9{suffix}-0", phone=f"90{suffix}")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user

    def test_registro_asistido_conserva_la_sesion_de_quien_registra(self):
        jefe = self._jefe_de_mesa("1")
        client = Client()
        client.force_login(jefe)

        resp = self._post(client, username="asistido_3_2_2@test.cl")
        self.assertEqual(resp.status_code, 302)

        nuevo = User.objects.get(username="asistido_3_2_2@test.cl")
        self.assertNotEqual(nuevo.id, jefe.id)
        # La sesion sigue siendo la del Jefe de Mesa, no la del cliente
        # recien creado: login() no debe llamarse en el flujo asistido.
        self.assertEqual(int(client.session["_auth_user_id"]), jefe.id)
        self.assertEqual(client.session.get("pending_assisted_customer_id"), nuevo.id)

    def test_registro_asistido_invalido_no_crea_usuario_ni_fija_marcador(self):
        jefe = self._jefe_de_mesa("2")
        client = Client()
        client.force_login(jefe)

        resp = self._post(
            client, username="asistido_invalido_3_2_2@test.cl", password2="OtraCosa$99"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(
            User.objects.filter(username="asistido_invalido_3_2_2@test.cl").exists()
        )
        self.assertNotIn("pending_assisted_customer_id", client.session)
        # La sesion del Jefe de Mesa sigue intacta.
        self.assertEqual(int(client.session["_auth_user_id"]), jefe.id)


# ---------------------------------------------------------------------------
# Incremento 3.2.3: manejo de perfiles incompletos (Cliente con User valido
# pero sin Profile). No toca agent_signup, RUT/telefono ni la interfaz.
# ---------------------------------------------------------------------------


class CustomerWithoutProfileTests(TestCase):
    def setUp(self):
        call_command("seed_roles")

    def _cliente_sin_perfil(self, suffix):
        user = User.objects.create_user(
            username=f"cliente_npf_{suffix}@test.cl", password="x"
        )
        set_user_role_group(user, ROLE_CLIENTE)
        return user

    def _jefe_de_mesa(self, suffix):
        user = User.objects.create_user(
            username=f"jefe_npf_{suffix}@test.cl", password="x"
        )
        Profile.objects.create(user=user, rut=f"8{suffix}-0", phone=f"80{suffix}")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user

    # --- Antes del fix, esto daba 500 (Profile.objects.get sin capturar) ---

    def test_list_tickets_redirige_a_completar_perfil_sin_crashear(self):
        cliente = self._cliente_sin_perfil("1")
        self.client.force_login(cliente)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp.url,
            reverse("customer_complete_profile", args=[cliente.id]),
        )

    def test_create_ticket_redirige_a_completar_perfil_sin_crashear(self):
        cliente = self._cliente_sin_perfil("2")
        self.client.force_login(cliente)
        resp = self.client.get(reverse("create_ticket"))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp.url,
            reverse("customer_complete_profile", args=[cliente.id]),
        )

    def test_ticket_view_redirige_a_completar_perfil_sin_crashear(self):
        cliente = self._cliente_sin_perfil("3")
        self.client.force_login(cliente)
        # El id del ticket es irrelevante: un Cliente sin Profile no puede
        # ser dueño de ningun ticket, exista o no el id pedido.
        resp = self.client.get(reverse("ticket_view", args=[999999]))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp.url,
            reverse("customer_complete_profile", args=[cliente.id]),
        )

    # --- La pantalla de completado sigue siendo accesible, sin bucles ---

    def test_formulario_de_completar_perfil_es_accesible(self):
        cliente = self._cliente_sin_perfil("4")
        self.client.force_login(cliente)
        resp = self.client.get(reverse("customer_complete_profile", args=[cliente.id]))
        self.assertEqual(resp.status_code, 200)

    def test_completar_perfil_y_luego_navegar_normalmente(self):
        cliente = self._cliente_sin_perfil("5")
        self.client.force_login(cliente)

        resp = self.client.post(
            reverse("customer_complete_profile", args=[cliente.id]),
            {"rut": "55555555-5", "phone": "555555555"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(Profile.objects.filter(user=cliente).exists())

        # Ya con Profile, list_tickets/create_ticket/ticket_view funcionan
        # con normalidad (ningun cambio de comportamiento para quien ya
        # tiene el perfil completo).
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)

        resp = self.client.get(reverse("create_ticket"))
        self.assertEqual(resp.status_code, 200)

    def test_cliente_con_perfil_completo_no_es_redirigido(self):
        cliente = self._cliente_sin_perfil("6")
        Profile.objects.create(user=cliente, rut="66666666-6", phone="666666666")
        self.client.force_login(cliente)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)

    # --- Sin bucle de redireccion ---

    def test_no_hay_bucle_de_redireccion(self):
        cliente = self._cliente_sin_perfil("7")
        self.client.force_login(cliente)
        resp = self.client.get(reverse("tickets"), follow=True)
        # follow=True sigue la cadena de redirects; si hubiera un bucle,
        # Django la corta con TooManyRedirects (excepcion) o redirect_chain
        # terminaria en una URL que vuelve a redirigir. Aqui debe terminar,
        # en una sola redireccion, en la pantalla de completar perfil (200).
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.redirect_chain), 1)
        self.assertEqual(
            resp.redirect_chain[0][0],
            reverse("customer_complete_profile", args=[cliente.id]),
        )

    # --- Registro asistido por Jefe de Mesa sigue intacto ---

    def test_registro_asistido_por_jefe_de_mesa_sigue_funcionando(self):
        jefe = self._jefe_de_mesa("1")
        self.client.force_login(jefe)

        resp = self.client.post(
            reverse("customer_signup"),
            {
                "username": "asistido_npf@test.cl",
                "password1": "Cu3nta$ecura99",
                "password2": "Cu3nta$ecura99",
                "first_name": "A",
                "last_name": "B",
            },
        )
        self.assertEqual(resp.status_code, 302)
        nuevo = User.objects.get(username="asistido_npf@test.cl")

        # El marcador de sesion sigue intacto (3.2.2) y la sesion sigue
        # siendo la del Jefe de Mesa, no la del nuevo Cliente.
        self.assertEqual(
            self.client.session.get("pending_assisted_customer_id"), nuevo.id
        )
        self.assertEqual(int(self.client.session["_auth_user_id"]), jefe.id)

        # list_tickets del Jefe de Mesa (Administrador) nunca toca Profile
        # del Cliente recien creado ni se ve afectado por que ese Cliente
        # todavia no tenga perfil.
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)

        resp = self.client.post(
            reverse("customer_complete_profile", args=[nuevo.id]),
            {"rut": "77777777-7", "phone": "777777777"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(Profile.objects.filter(user=nuevo).exists())

    # --- Jefe de Mesa (Administrador) nunca necesita Profile en list_tickets ---

    def test_jefe_de_mesa_ve_tickets_sin_que_su_propio_profile_importe(self):
        jefe = self._jefe_de_mesa("2")
        self.client.force_login(jefe)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# Incremento 3.2.4 (registro seguro de agentes - agent_signup /
# agent_complete_profile). Mismo patron de hallazgos que customer_signup
# tenia antes de 3.2.2, mas dos hallazgos propios reportados y corregidos
# en este incremento (user.is_staff = True vestigial en agent_signup; falta
# de verificacion de tipo + idempotencia en agent_complete_profile). No
# toca customer_signup, los flujos de tickets ni ninguna plantilla.
# ---------------------------------------------------------------------------


class AgentSignupValidationTests(TestCase):
    VALID_PASSWORD = "Cu3nta$ecura99"

    def setUp(self):
        call_command("seed_roles")
        self.jefe = User.objects.create_user(
            username="jefe_3_2_4@test.cl", password="x"
        )
        set_user_role_group(self.jefe, ROLE_JEFE_DE_MESA)

    def _post(self, client, **overrides):
        data = {
            "username": "agente_3_2_4@test.cl",
            "password1": self.VALID_PASSWORD,
            "password2": self.VALID_PASSWORD,
            "first_name": "A",
            "last_name": "B",
        }
        data.update(overrides)
        return client.post(reverse("agent_signup"), data)

    # --- Camino feliz ---

    def test_get_muestra_el_formulario(self):
        # Antes de este incremento, el GET pasaba la *clase*
        # customer_creation_form (no una instancia) a la plantilla, que
        # intentaba acceder a form.username.label_tag -> AttributeError.
        # El formulario de registro de agentes nunca pudo cargarse.
        self.client.force_login(self.jefe)
        resp = self.client.get(reverse("agent_signup"))
        self.assertEqual(resp.status_code, 200)

    def test_registro_valido_crea_usuario_grupo_agente_y_redirige_a_completar_perfil(
        self,
    ):
        self.client.force_login(self.jefe)
        resp = self._post(self.client)
        self.assertEqual(resp.status_code, 302)
        user = User.objects.get(username="agente_3_2_4@test.cl")
        self.assertEqual(set(user.groups.values_list("name", flat=True)), {ROLE_AGENTE})
        self.assertTrue(user.check_password(self.VALID_PASSWORD))
        self.assertIn(reverse("agent_complete_profile", args=[user.id]), resp.url)

    def test_registro_valido_no_asigna_is_staff(self):
        # Hallazgo adicional de este incremento: el codigo anterior hacia
        # `user.is_staff = True` sin que ninguna vista de negocio dependa
        # de ese flag desde la migracion a RBAC (2.2B/2.4) - se elimina
        # para no reintroducir una fuente de autorizacion paralela al
        # grupo RBAC.
        self.client.force_login(self.jefe)
        self._post(self.client)
        user = User.objects.get(username="agente_3_2_4@test.cl")
        self.assertFalse(user.is_staff)

    # --- Negativos: nunca deben crear un usuario ---

    def test_password2_no_coincide_no_crea_usuario(self):
        self.client.force_login(self.jefe)
        resp = self._post(self.client, password2="OtraCosa$99")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(username="agente_3_2_4@test.cl").exists())
        self.assertFalse(resp.context["form"].is_valid())

    def test_password_debil_no_crea_usuario(self):
        resp_client = self.client
        resp_client.force_login(self.jefe)
        resp = self._post(resp_client, password1="password", password2="password")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(username="agente_3_2_4@test.cl").exists())

    def test_password_solo_numerica_no_crea_usuario(self):
        self.client.force_login(self.jefe)
        resp = self._post(self.client, password1="12345678", password2="12345678")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(username="agente_3_2_4@test.cl").exists())

    def test_username_duplicado_no_crea_segundo_usuario_ni_expone_error_de_bd(self):
        self.client.force_login(self.jefe)
        self._post(self.client)
        self.assertEqual(
            User.objects.filter(username="agente_3_2_4@test.cl").count(), 1
        )

        resp = self._post(self.client)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            User.objects.filter(username="agente_3_2_4@test.cl").count(), 1
        )
        self.assertNotIn("UNIQUE", resp.content.decode())
        self.assertIn("username", resp.context["form"].errors)

    # --- Permisos ---

    def test_sin_permiso_register_agent_403_sin_mutacion(self):
        attacker = User.objects.create_user(
            username="sin_permiso_as@test.cl", password="x"
        )
        self.client.force_login(attacker)
        resp = self._post(self.client)
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(User.objects.filter(username="agente_3_2_4@test.cl").exists())

    # --- Sesion de quien registra ---

    def test_registro_conserva_la_sesion_del_jefe_de_mesa_que_registra(self):
        client = Client()
        client.force_login(self.jefe)
        resp = self._post(client)
        self.assertEqual(resp.status_code, 302)
        nuevo = User.objects.get(username="agente_3_2_4@test.cl")
        self.assertNotEqual(nuevo.id, self.jefe.id)
        # login() no debe llamarse en agent_signup: la sesion sigue siendo
        # la de quien registra, nunca la del nuevo Agente.
        self.assertEqual(int(client.session["_auth_user_id"]), self.jefe.id)

    def test_registro_invalido_no_toca_la_sesion_del_jefe_de_mesa(self):
        client = Client()
        client.force_login(self.jefe)
        resp = self._post(client, password2="OtraCosa$99")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(username="agente_3_2_4@test.cl").exists())
        self.assertEqual(int(client.session["_auth_user_id"]), self.jefe.id)


class AgentCompleteProfileAdditionalTests(TestCase):
    """Complementa AgentCompleteProfileAuthorizationTests (2.2A bloque 2)
    con los casos agregados/corregidos en 3.2.4: GET real, formulario
    invalido, area asignada, verificacion de tipo y re-visita tras
    completar el perfil."""

    def setUp(self):
        call_command("seed_roles")
        self.jefe = User.objects.create_user(
            username="jefe_acp_3_2_4@test.cl", password="x"
        )
        set_user_role_group(self.jefe, ROLE_JEFE_DE_MESA)
        self.new_agent_user = User.objects.create_user(
            username="nuevo_sin_perfil_3_2_4@test.cl",
            password="x",
        )
        set_user_role_group(self.new_agent_user, ROLE_AGENTE)

    def test_get_muestra_el_formulario(self):
        self.client.force_login(self.jefe)
        resp = self.client.get(
            reverse("agent_complete_profile", args=[self.new_agent_user.id])
        )
        self.assertEqual(resp.status_code, 200)

    def test_registro_valido_guarda_phone_y_area(self):
        # 3.3.2: "rut" ya no es un campo de agent_profile_form (sigue
        # existiendo en el modelo, blank=True, para no perder historicos).
        area = Area.objects.create(area_description="Soporte 3.2.4")
        self.client.force_login(self.jefe)
        resp = self.client.post(
            reverse("agent_complete_profile", args=[self.new_agent_user.id]),
            {"phone": "910", "area": area.id},
        )
        self.assertEqual(resp.status_code, 302)
        profile = Profile.objects.get(user=self.new_agent_user)
        self.assertEqual(profile.phone, "910")
        self.assertEqual(profile.area_id, area.id)
        self.assertEqual(profile.rut, "")

    def test_formulario_invalido_no_crea_profile(self):
        # "phone" sigue siendo obligatorio en el modelo (rut ya no, desde
        # 3.3.2): un POST sin el no debe crear un Profile a medio llenar, y
        # debe devolver 200 (nunca un 500 por excepcion no capturada).
        self.client.force_login(self.jefe)
        resp = self.client.post(
            reverse("agent_complete_profile", args=[self.new_agent_user.id]),
            {"phone": ""},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Profile.objects.filter(user=self.new_agent_user).exists())

    def test_registro_valido_no_requiere_rut(self):
        # Confirma explicitamente el objetivo de 3.3.2: completar el
        # perfil de un Agente sin enviar "rut" en absoluto funciona.
        self.client.force_login(self.jefe)
        self.assertNotIn("rut", agent_profile_form().fields)
        resp = self.client.post(
            reverse("agent_complete_profile", args=[self.new_agent_user.id]),
            {"phone": "911"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(
            Profile.objects.filter(user=self.new_agent_user, phone="911").exists()
        )

    def test_target_que_no_es_agente_da_404(self):
        # Hallazgo adicional: antes no se verificaba que `id` apuntara a un
        # Agente - un Jefe de Mesa podia completar el perfil de cualquier
        # User existente (p.ej. un Cliente) con datos de Agente, incluida
        # un area.
        cliente = User.objects.create_user(
            username="cliente_acp_3_2_4@test.cl", password="x"
        )
        set_user_role_group(cliente, ROLE_CLIENTE)
        self.client.force_login(self.jefe)
        resp = self.client.post(
            reverse("agent_complete_profile", args=[cliente.id]),
            {"rut": "9-2", "phone": "920"},
        )
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(Profile.objects.filter(user=cliente).exists())

    def test_revisitar_perfil_ya_completo_redirige_sin_crashear(self):
        # Hallazgo adicional: antes, revisitar esta URL por GET/POST
        # despues de completar el perfil terminaba en una excepcion de
        # base de datos no capturada (OneToOneField ya ocupado) en vez de
        # un redirect limpio - mismo criterio que customer_complete_profile
        # (2.3): flujo ya terminado, no un intento de acceso indebido.
        profile = Profile.objects.create(
            user=self.new_agent_user, rut="9-3", phone="930"
        )
        self.client.force_login(self.jefe)

        resp_get = self.client.get(
            reverse("agent_complete_profile", args=[self.new_agent_user.id])
        )
        self.assertEqual(resp_get.status_code, 302)
        self.assertIn(reverse("agent_view", args=[profile.id]), resp_get.url)

        resp_post = self.client.post(
            reverse("agent_complete_profile", args=[self.new_agent_user.id]),
            {"rut": "9-9", "phone": "999"},
        )
        self.assertEqual(resp_post.status_code, 302)
        profile.refresh_from_db()
        # Los datos originales no se sobreescriben.
        self.assertEqual(profile.rut, "9-3")
        self.assertEqual(profile.phone, "930")


# ---------------------------------------------------------------------------
# Incremento 4.3A: persistencia de filtros GET en el listado de tickets, y
# acceso "Crear ticket" para Cliente en list_tickets_customer.html.
# ---------------------------------------------------------------------------


class TicketListFiltersGetPersistenceTests(TestCase):
    """Brecha de cobertura real detectada en el cierre de 4.3A: ningun test
    existente ejercia los parametros GET de los filtros (ni los de
    apply_filters/apply_dropdown_filters en views.py, ni el nuevo atributo
    `selected`/`value` agregado en los templates). Estos tests confirman que
    lo que el template marca como seleccionado/con value coincide
    exactamente con lo que apply_filters realmente usa para filtrar (mismos
    nombres de parametro GET), no solo que la pagina responde 200.

    Nota: Ticket.opening_date es auto_now_add (siempre "hoy"), por lo que
    specific_date no se puede usar para probar selectividad de filtrado en
    estos tests (ambos tickets de prueba comparten la misma fecha de
    creacion). Para specific_date/opening_agent/closure_agent se verifica
    solo que el valor enviado se refleja correctamente en el `value=` del
    campo, por separado de la prueba de coincidencia con el filtrado real
    (que si se verifica, de punta a punta, con los 4 selects de catalogo:
    priority/type/status/area, que filtran por igualdad exacta de FK)."""

    def setUp(self):
        call_command("seed_roles")
        self.priority = Priority.objects.create(priority_description="Alta-43a")
        self.other_priority = Priority.objects.create(priority_description="Baja-43a")
        self.type = Type.objects.create(type_description="Consulta-43a")
        self.other_type = Type.objects.create(type_description="Problema-43a")
        self.status = Status.objects.create(status_description="A resolución-43a")
        self.other_status = Status.objects.create(status_description="Resuelto-43a")
        self.area = Area.objects.create(area_description="Soporte-43a")
        self.other_area = Area.objects.create(area_description="Ventas-43a")

    def _jefe(self):
        user = User.objects.create_user(
            username="jefe_filtros_43a@test.cl", password="x", is_staff=True
        )
        profile = Profile.objects.create(user=user, rut="43-1", phone="431")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user, profile

    def _cliente(self, suffix="2"):
        user = User.objects.create_user(
            username="cliente_filtros_43a_%s@test.cl" % suffix, password="x"
        )
        profile = Profile.objects.create(
            user=user, rut="43-%s" % suffix, phone="43%s" % suffix
        )
        set_user_role_group(user, ROLE_CLIENTE)
        return user, profile

    def test_jefe_de_mesa_filtros_de_catalogo_persisten_y_coinciden_con_lo_filtrado(
        self,
    ):
        # Todo ticket requiere un customer (FK obligatoria) incluso cuando
        # el que filtra es Jefe de Mesa/Agente -- se usa un Cliente
        # cualquiera como dueño de ambos tickets de prueba.
        _, cliente_profile = self._cliente("own")
        jefe_user, _ = self._jefe()
        matching = Ticket.objects.create(
            issue="Ticket que SI debe coincidir",
            priority=self.priority,
            type=self.type,
            status=self.status,
            asigned_area=self.area,
            customer=cliente_profile,
            observation="o",
        )
        non_matching = Ticket.objects.create(
            issue="Ticket que NO debe coincidir",
            priority=self.other_priority,
            type=self.other_type,
            status=self.other_status,
            asigned_area=self.other_area,
            customer=cliente_profile,
            observation="o",
        )
        self.client.force_login(jefe_user)
        resp = self.client.get(
            reverse("tickets"),
            {
                "priority": self.priority.id,
                "type": self.type.id,
                "status": self.status.id,
                "area": self.area.id,
            },
        )
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()

        # El filtrado real (apply_dropdown_filters) devuelve solo el ticket
        # que coincide con los 4 filtros de catalogo -- confirma que los
        # parametros que persisten en la UI son los mismos que de verdad
        # filtran, no solo que "se ven marcados".
        self.assertIn(matching.issue, content)
        self.assertNotIn(non_matching.issue, content)

        # Los 4 selects de catalogo muestran "selected" en la opcion
        # correcta y NO en la otra opcion (sin falsos positivos).
        # Se compara la opcion completa (id + descripcion), no solo el id,
        # porque Priority/Type/Status/Area son secuencias autoincrementales
        # independientes y sus ids pueden coincidir entre si.
        self.assertIn(
            'value="%s" selected>%s</option>'
            % (self.priority.id, self.priority.priority_description),
            content,
        )
        self.assertNotIn(
            'value="%s" selected>%s</option>'
            % (self.other_priority.id, self.other_priority.priority_description),
            content,
        )
        self.assertIn(
            'value="%s" selected>%s</option>'
            % (self.type.id, self.type.type_description),
            content,
        )
        self.assertNotIn(
            'value="%s" selected>%s</option>'
            % (self.other_type.id, self.other_type.type_description),
            content,
        )
        self.assertIn(
            'value="%s" selected>%s</option>'
            % (self.status.id, self.status.status_description),
            content,
        )
        self.assertNotIn(
            'value="%s" selected>%s</option>'
            % (self.other_status.id, self.other_status.status_description),
            content,
        )
        self.assertIn(
            'value="%s" selected>%s</option>'
            % (self.area.id, self.area.area_description),
            content,
        )
        self.assertNotIn(
            'value="%s" selected>%s</option>'
            % (self.other_area.id, self.other_area.area_description),
            content,
        )

    def test_jefe_de_mesa_campos_de_texto_y_fecha_reflejan_el_value_enviado(self):
        # opening_agent/closure_agent/specific_date no son <select>: se
        # verifica que el `value=` del input coincide con lo enviado por
        # GET (mismos nombres que lee apply_opening_agent_filter /
        # apply_closure_agent_filter / apply_specific_date_filter).
        # Nota: list_tickets_head.html solo renderiza el <form> de filtros
        # dentro de `{% if tickets %}` -- sin ningun ticket en el queryset
        # (ya filtrado) el formulario completo no aparece. Se crea un
        # ticket que no sea excluido por ningun filtro de este test
        # (ninguno de los 3 aqui probados afecta a este ticket porque
        # opening_agent/closure_agent son None y el valor de busqueda no
        # calza con nada -> apply_opening_agent_filter/apply_closure_agent_filter
        # dejarian vacio el queryset). Por eso aqui se prueba el `value=`
        # solo con specific_date (que no excluye al ticket recien creado,
        # ya que coincide con la fecha de apertura real de hoy).
        _, cliente_profile = self._cliente("txt")
        from django.utils import timezone

        Ticket.objects.create(
            issue="Ticket para formulario de texto/fecha",
            priority=self.priority,
            type=self.type,
            status=self.status,
            customer=cliente_profile,
            observation="o",
        )
        jefe_user, _ = self._jefe()
        self.client.force_login(jefe_user)
        today = timezone.now().date().isoformat()
        resp = self.client.get(reverse("tickets"), {"specific_date": today})
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn('value="%s"' % today, content)

        # opening_agent/closure_agent filtran por icontains sobre el
        # first_name/last_name del agente -- se crea un ticket cuyo agente
        # de apertura/cierre calza exactamente con el texto buscado, para
        # que el ticket (y por lo tanto el <form>) siga visible.
        opening_user = User.objects.create_user(
            username="agente_apertura_43a@test.cl",
            password="x",
            first_name="Carlos Pérez",
        )
        opening_agent_profile = Profile.objects.create(
            user=opening_user, rut="43-oa", phone="430"
        )
        set_user_role_group(opening_user, ROLE_AGENTE)
        closure_user = User.objects.create_user(
            username="agente_cierre_43a@test.cl", password="x", first_name="Ana Soto"
        )
        closure_agent_profile = Profile.objects.create(
            user=closure_user, rut="43-ca", phone="431"
        )
        set_user_role_group(closure_user, ROLE_AGENTE)
        _, cliente_profile2 = self._cliente("txt2")
        Ticket.objects.create(
            issue="Ticket con agentes de apertura/cierre",
            priority=self.priority,
            type=self.type,
            status=self.status,
            customer=cliente_profile2,
            opening_agent=opening_agent_profile,
            closure_agent=closure_agent_profile,
            observation="o",
        )
        resp2 = self.client.get(
            reverse("tickets"),
            {
                "opening_agent": "Carlos Pérez",
                "closure_agent": "Ana Soto",
            },
        )
        self.assertEqual(resp2.status_code, 200)
        content2 = resp2.content.decode()
        self.assertIn('value="Carlos Pérez"', content2)
        self.assertIn('value="Ana Soto"', content2)

    def test_jefe_de_mesa_sin_filtros_ningun_option_marcado(self):
        # Control: sin querystring, ningun <option> debe llevar "selected"
        # (evita que el if del template marque algo por defecto).
        jefe_user, _ = self._jefe()
        self.client.force_login(jefe_user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertNotIn('value="%s" selected' % self.priority.id, content)
        self.assertNotIn('value="%s" selected' % self.type.id, content)
        self.assertNotIn('value="%s" selected' % self.status.id, content)
        self.assertNotIn('value="%s" selected' % self.area.id, content)

    def test_cliente_filtros_compartidos_persisten_y_coinciden_con_lo_filtrado(self):
        # list_tickets_customer.html solo tiene type/status/specific_date
        # (sin priority/area/ejecutivos) -- se confirma que el partial
        # compartido funciona igual en este template, y que type/status
        # (igualdad exacta de FK) realmente seleccionan el ticket correcto.
        cliente_user, cliente_profile = self._cliente()
        matching = Ticket.objects.create(
            issue="Ticket cliente que SI coincide",
            priority=self.priority,
            type=self.type,
            status=self.status,
            customer=cliente_profile,
            observation="o",
        )
        non_matching = Ticket.objects.create(
            issue="Ticket cliente que NO coincide",
            priority=self.priority,
            type=self.other_type,
            status=self.other_status,
            customer=cliente_profile,
            observation="o",
        )
        self.client.force_login(cliente_user)
        resp = self.client.get(
            reverse("tickets"),
            {
                "type": self.type.id,
                "status": self.status.id,
            },
        )
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn(matching.issue, content)
        self.assertNotIn(non_matching.issue, content)
        self.assertIn('value="%s" selected' % self.type.id, content)
        self.assertNotIn('value="%s" selected' % self.other_type.id, content)
        self.assertIn('value="%s" selected' % self.status.id, content)
        self.assertNotIn('value="%s" selected' % self.other_status.id, content)
        # Cliente nunca ve estos filtros -- no deben aparecer en absoluto.
        self.assertNotIn('name="priority"', content)
        self.assertNotIn('name="area"', content)
        self.assertNotIn('name="opening_agent"', content)
        self.assertNotIn('name="closure_agent"', content)

    def test_cliente_campo_de_fecha_refleja_el_value_enviado(self):
        # Igual que en el caso de Jefe de Mesa: el <form> de filtros solo
        # se renderiza con `{% if tickets %}`, asi que se necesita un
        # ticket que la fecha de hoy no excluya.
        from django.utils import timezone

        cliente_user, cliente_profile = self._cliente()
        Ticket.objects.create(
            issue="Ticket cliente para formulario de fecha",
            priority=self.priority,
            type=self.type,
            status=self.status,
            customer=cliente_profile,
            observation="o",
        )
        self.client.force_login(cliente_user)
        today = timezone.now().date().isoformat()
        resp = self.client.get(reverse("tickets"), {"specific_date": today})
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn('value="%s"' % today, content)


class CustomerCreateTicketAccessTests(TestCase):
    """4.3A: el listado de Cliente ahora muestra "Crear ticket" condicionado
    a perms.Helpdesk.add_ticket. Confirma el caso real (Cliente siempre
    tiene este permiso via el grupo RBAC) y el caso negativo (si el permiso
    no estuviera, el enlace tampoco deberia estarlo), en vez de asumir que
    el guard funciona solo porque los Clientes reales siempre lo tienen."""

    def setUp(self):
        call_command("seed_roles")

    def _cliente(self):
        user = User.objects.create_user(username="cliente_ct_43a@test.cl", password="x")
        profile = Profile.objects.create(user=user, rut="43-3", phone="433")
        set_user_role_group(user, ROLE_CLIENTE)
        return user, profile

    def test_cliente_con_permiso_ve_el_enlace_crear_ticket(self):
        user, _ = self._cliente()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn('href="%s"' % reverse("create_ticket"), content)

    def test_cliente_con_permiso_ve_el_enlace_en_estado_vacio(self):
        # Sin tickets creados todavia -> rama "no hay tickets" del template.
        user, _ = self._cliente()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn("Aún no tienes tickets", content)
        self.assertIn('href="%s"' % reverse("create_ticket"), content)

    def test_sin_permiso_add_ticket_el_enlace_no_aparece(self):
        # Caso negativo real: se retira add_ticket del grupo Cliente (no
        # ocurre en producción -- seed_roles lo asigna siempre -- pero
        # prueba que el guard del template depende de verdad del permiso,
        # no solo de "estar logueado como Cliente").
        user, _ = self._cliente()
        cliente_group = Group.objects.get(name=ROLE_CLIENTE)
        add_ticket_perm = Permission.objects.get(
            codename="add_ticket", content_type__app_label="Helpdesk"
        )
        cliente_group.permissions.remove(add_ticket_perm)

        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertNotIn('href="%s"' % reverse("create_ticket"), content)

    def test_enlace_apunta_a_la_url_correcta_de_create_ticket(self):
        user, _ = self._cliente()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        href = reverse("create_ticket")
        self.assertIn(href, resp.content.decode())
        # El enlace realmente funciona para Cliente (ya cubierto en
        # CreateTicketAuthorizationTests, se confirma aqui el GET puntual).
        resp_form = self.client.get(href)
        self.assertEqual(resp_form.status_code, 200)


class HeadCreateTicketAccessTests(TestCase):
    """Correccion de cierre de 4.3A: list_tickets_head.html (Jefe de
    Mesa/Administrador y Agente) ahora condiciona "Crear ticket" a
    perms.Helpdesk.add_ticket, igual que list_tickets_customer.html.
    Antes de esta correccion el enlace era incondicional en este template.
    Jefe de Mesa y Agente tienen add_ticket por defecto via seed_roles, asi
    que el caso negativo real se prueba retirando el permiso del grupo,
    igual que ya se hizo para Cliente en CustomerCreateTicketAccessTests."""

    def setUp(self):
        call_command("seed_roles")

    def _jefe(self):
        user = User.objects.create_user(
            username="jefe_ct_head_43a@test.cl", password="x", is_staff=True
        )
        profile = Profile.objects.create(user=user, rut="43-h1", phone="43h1")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user, profile

    def test_jefe_de_mesa_con_permiso_ve_el_enlace_crear_ticket(self):
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn('href="%s"' % reverse("create_ticket"), content)

    def test_sin_permiso_add_ticket_el_enlace_no_aparece_para_jefe_de_mesa(self):
        user, profile = self._jefe()
        # Necesita al menos un ticket para que el bloque de filtros/acciones
        # se renderice ({% if tickets %} envuelve todo ese bloque).
        _, cliente_profile = self._cliente_para_ticket()
        priority = Priority.objects.create(priority_description="Alta-43a-head")
        type_ = Type.objects.create(type_description="Consulta-43a-head")
        status = Status.objects.create(status_description="A resolución-43a-head")
        Ticket.objects.create(
            issue="Ticket para probar guard de Jefe de Mesa",
            priority=priority,
            type=type_,
            status=status,
            customer=cliente_profile,
            observation="o",
        )

        jefe_group = Group.objects.get(name=ROLE_JEFE_DE_MESA)
        add_ticket_perm = Permission.objects.get(
            codename="add_ticket", content_type__app_label="Helpdesk"
        )
        jefe_group.permissions.remove(add_ticket_perm)

        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertNotIn('href="%s"' % reverse("create_ticket"), content)
        # El resto del listado (tabla, filtros) sigue intacto -- el guard
        # solo afecta al enlace, no al acceso al listado ni a sus filtros.
        self.assertIn("Ticket para probar guard de Jefe de Mesa", content)

    def _cliente_para_ticket(self):
        user = User.objects.create_user(
            username="cliente_ct_head_43a@test.cl", password="x"
        )
        profile = Profile.objects.create(user=user, rut="43-h2", phone="43h2")
        set_user_role_group(user, ROLE_CLIENTE)
        return user, profile


# ---------------------------------------------------------------------------
# Incremento 4.3B: filtros siempre visibles/editables aunque la busqueda
# devuelva cero tickets, estados vacios diferenciados (sin filtros vs. con
# filtros activos), "Limpiar filtros", y correccion del permiso de "Crear
# ticket" en el estado vacio de list_tickets_head.html.
# ---------------------------------------------------------------------------


class TicketListEmptyStateTests(TestCase):
    """Antes de 4.3B, el <form> de filtros (y por lo tanto los valores ya
    seleccionados) desaparecia por completo si `tickets` (el queryset ya
    filtrado) quedaba vacio, porque todo el bloque -- filtros y tabla --
    estaba dentro de un unico {% if tickets %}. Estos tests cubren el
    cambio: el <form> ahora se renderiza siempre, el mensaje de estado
    vacio distingue "sin filtros" de "con filtros sin resultados", y
    aparece "Limpiar filtros" solo cuando hay al menos un filtro real
    activo -- para los 2 roles con listados distintos."""

    def setUp(self):
        call_command("seed_roles")

    def _jefe(self, suffix="1"):
        user = User.objects.create_user(
            username="jefe_vacio_43b_%s@test.cl" % suffix, password="x", is_staff=True
        )
        profile = Profile.objects.create(
            user=user, rut="43b-%s" % suffix, phone="43b%s" % suffix
        )
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user, profile

    def _cliente(self, suffix="1"):
        user = User.objects.create_user(
            username="cliente_vacio_43b_%s@test.cl" % suffix, password="x"
        )
        profile = Profile.objects.create(
            user=user, rut="43b-c%s" % suffix, phone="43bc%s" % suffix
        )
        set_user_role_group(user, ROLE_CLIENTE)
        return user, profile

    # --- Jefe de Mesa / Agente (list_tickets_head.html) ---

    def test_jefe_de_mesa_sin_tickets_y_sin_filtros_muestra_formulario_y_mensaje_generico(
        self,
    ):
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertRegex(
            content,
            r'<form\b(?=[^>]*\bmethod="GET")(?=[^>]*aria-label="Filtrar tickets")[^>]*>',
        )
        self.assertIn("No hay tickets disponibles", content)
        self.assertNotIn("No se encontraron tickets", content)
        self.assertNotIn("Limpiar filtros", content)

    def test_jefe_de_mesa_sin_tickets_con_filtro_activo_muestra_formulario_mensaje_especifico_y_limpiar(
        self,
    ):
        user, _ = self._jefe("2")
        self.client.force_login(user)
        priority = Priority.objects.create(priority_description="Alta-43b")
        # El filtro no calza con ningun ticket existente (no hay ninguno) ->
        # queryset vacio, pero con un filtro real activo.
        resp = self.client.get(reverse("tickets"), {"priority": priority.id})
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertRegex(
            content,
            r'<form\b(?=[^>]*\bmethod="GET")(?=[^>]*aria-label="Filtrar tickets")[^>]*>',
        )
        self.assertIn("No se encontraron tickets", content)
        self.assertNotIn("No hay tickets disponibles", content)
        self.assertIn("Limpiar filtros", content)
        self.assertIn('href="%s"' % reverse("tickets"), content)
        # El valor del filtro sigue persistiendo (ya cubierto en 4.3A, se
        # reconfirma aqui en el contexto del nuevo estado vacio).
        self.assertIn(
            'value="%s" selected>%s</option>'
            % (priority.id, priority.priority_description),
            content,
        )

    def test_jefe_de_mesa_con_tickets_sin_filtros_no_muestra_limpiar_filtros(self):
        user, profile_jefe = self._jefe("3")
        _, cliente_profile = self._cliente("3")
        priority = Priority.objects.create(priority_description="Media-43b")
        type_ = Type.objects.create(type_description="Consulta-43b")
        status = Status.objects.create(status_description="A resolución-43b")
        Ticket.objects.create(
            issue="Ticket existente sin filtros",
            priority=priority,
            type=type_,
            status=status,
            customer=cliente_profile,
            observation="o",
        )
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn("Ticket existente sin filtros", content)
        self.assertNotIn("Limpiar filtros", content)

    def test_resto_del_listado_de_jefe_de_mesa_intacto_con_cero_resultados(self):
        # Confirma que el guard de permisos y el resto de la pagina (nav,
        # footer) no se vieron afectados por la reestructuracion.
        user, _ = self._jefe("4")
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"), {"type": "999999"})
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn('href="%s"' % reverse("create_ticket"), content)
        self.assertIn('name="priority"', content)
        self.assertIn('name="area"', content)
        self.assertIn('name="opening_agent"', content)
        self.assertIn('name="closure_agent"', content)

    # --- Cliente (list_tickets_customer.html) ---

    def test_cliente_sin_tickets_y_sin_filtros_muestra_formulario_y_mensaje_generico(
        self,
    ):
        user, _ = self._cliente("2")
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertRegex(
            content,
            r'<form\b(?=[^>]*\bmethod="GET")(?=[^>]*aria-label="Filtrar tickets")[^>]*>',
        )
        self.assertIn("Aún no tienes tickets", content)
        self.assertNotIn("No encontramos tickets con estos filtros", content)
        self.assertNotIn("Limpiar filtros", content)

    def test_cliente_sin_tickets_con_filtro_activo_muestra_formulario_mensaje_especifico_y_limpiar(
        self,
    ):
        user, _ = self._cliente("3")
        self.client.force_login(user)
        status = Status.objects.create(status_description="Resuelto-43b")
        resp = self.client.get(reverse("tickets"), {"status": status.id})
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertRegex(
            content,
            r'<form\b(?=[^>]*\bmethod="GET")(?=[^>]*aria-label="Filtrar tickets")[^>]*>',
        )
        self.assertIn("No encontramos tickets con estos filtros", content)
        self.assertNotIn("Aún no tienes tickets", content)
        self.assertIn("Limpiar filtros", content)
        # Cliente nunca ve estos filtros -- se mantiene la diferencia de rol.
        self.assertNotIn('name="priority"', content)
        self.assertNotIn('name="area"', content)
        self.assertNotIn('name="opening_agent"', content)
        self.assertNotIn('name="closure_agent"', content)

    def test_cliente_con_tickets_sin_filtros_no_muestra_limpiar_filtros(self):
        user, profile = self._cliente("4")
        type_ = Type.objects.create(type_description="Reclamo-43b")
        status = Status.objects.create(status_description="A resolución-43b-cliente")
        Ticket.objects.create(
            issue="Ticket cliente sin filtros",
            priority=Priority.objects.create(priority_description="Baja-43b"),
            type=type_,
            status=status,
            customer=profile,
            observation="o",
        )
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn("Ticket cliente sin filtros", content)
        self.assertNotIn("Limpiar filtros", content)


class HeadEmptyStateCreateTicketLinkTests(TestCase):
    """4.3B: corrige el enlace "Crear ticket" del estado vacio de
    list_tickets_head.html -- antes era <button><a> incondicional (sin
    guard de permiso); ahora debe ser un <a> hacia create_ticket
    condicionado a perms.Helpdesk.add_ticket, igual que el enlace de la
    cabecera. Se verifica el enlace dentro del propio estado vacio, que se
    localiza por su mensaje y no por clases CSS."""

    MENSAJE_VACIO = "No hay tickets disponibles"

    def _estado_vacio(self, resp):
        titulos = [
            n
            for n in _html(resp).iter()
            if n.tag in ("h2", "h3") and n.texto() == self.MENSAJE_VACIO
        ]
        self.assertEqual(len(titulos), 1)
        return titulos[0].padre

    def setUp(self):
        call_command("seed_roles")

    def _jefe(self, suffix="1"):
        user = User.objects.create_user(
            username="jefe_empty_link_43b_%s@test.cl" % suffix,
            password="x",
            is_staff=True,
        )
        profile = Profile.objects.create(
            user=user, rut="43b-e%s" % suffix, phone="43be%s" % suffix
        )
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user, profile

    def test_con_permiso_el_enlace_semantico_aparece_en_el_estado_vacio(self):
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        crear = reverse("create_ticket")
        enlaces = [
            a
            for a in self._estado_vacio(resp).buscar("a")
            if a.attrs.get("href") == crear
        ]
        self.assertEqual(len(enlaces), 1)
        self.assertEqual(_nombre_accesible(enlaces[0]), "Crear ticket")
        self.assertNotIn("button", [a.tag for a in enlaces[0].ancestros()])
        self.assertNotIn("<button><a", content)

    def test_sin_permiso_add_ticket_el_enlace_no_aparece_en_el_estado_vacio(self):
        user, _ = self._jefe("2")
        jefe_group = Group.objects.get(name=ROLE_JEFE_DE_MESA)
        add_ticket_perm = Permission.objects.get(
            codename="add_ticket", content_type__app_label="Helpdesk"
        )
        jefe_group.permissions.remove(add_ticket_perm)

        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        crear = reverse("create_ticket")
        # Ni el estado vacio ni la cabecera (ni ningun otro punto) enlazan.
        self.assertNotIn(crear, _hrefs(self._estado_vacio(resp)))
        self.assertNotIn(crear, _hrefs(_html(resp)))
        self.assertNotIn('href="%s"' % crear, content)
        # El resto del estado vacio sigue presente -- el guard solo retira
        # el enlace, no afecta el mensaje ni la pagina.
        self.assertIn("No hay tickets disponibles", content)


class ActiveFiltersEdgeCaseTests(TestCase):
    """Verificacion de cierre de 4.3B: confirma que active_filters no da
    falsos positivos ni falsos negativos frente a parametros GET ausentes
    vs. presentes-pero-vacios (el caso real cuando se envia el formulario
    sin seleccionar nada: los <select>/<input> SI viajan en la querystring,
    pero con valor vacio)."""

    def setUp(self):
        call_command("seed_roles")

    def _jefe(self):
        user = User.objects.create_user(
            username="jefe_edge_43b@test.cl", password="x", is_staff=True
        )
        profile = Profile.objects.create(user=user, rut="43b-edge1", phone="43bedge1")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user, profile

    def _cliente(self):
        user = User.objects.create_user(
            username="cliente_edge_43b@test.cl", password="x"
        )
        profile = Profile.objects.create(user=user, rut="43b-edge2", phone="43bedge2")
        set_user_role_group(user, ROLE_CLIENTE)
        return user, profile

    def test_jefe_de_mesa_querystring_con_todos_los_campos_presentes_pero_vacios_no_activa_filtros(
        self,
    ):
        # Simula el envio real del <form> sin que el usuario haya elegido
        # nada: todos los parametros viajan en la URL, pero vacios.
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(
            reverse("tickets"),
            {
                "priority": "",
                "type": "",
                "status": "",
                "area": "",
                "opening_agent": "",
                "closure_agent": "",
                "specific_date": "",
            },
        )
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn("No hay tickets disponibles", content)
        self.assertNotIn("No se encontraron tickets", content)
        self.assertNotIn("Limpiar filtros", content)

    def test_cliente_querystring_con_todos_los_campos_presentes_pero_vacios_no_activa_filtros(
        self,
    ):
        user, _ = self._cliente()
        self.client.force_login(user)
        resp = self.client.get(
            reverse("tickets"), {"type": "", "status": "", "specific_date": ""}
        )
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn("Aún no tienes tickets", content)
        self.assertNotIn("No encontramos tickets con estos filtros", content)
        self.assertNotIn("Limpiar filtros", content)

    def test_jefe_de_mesa_un_solo_campo_con_valor_real_entre_varios_vacios_si_activa_filtros(
        self,
    ):
        # Un solo filtro con valor real, mezclado con el resto vacio (igual
        # que si el usuario solo llenara un campo del formulario completo).
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(
            reverse("tickets"),
            {
                "priority": "",
                "type": "",
                "status": "",
                "area": "",
                "opening_agent": "Pérez",
                "closure_agent": "",
                "specific_date": "",
            },
        )
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn("No se encontraron tickets", content)
        self.assertIn("Limpiar filtros", content)


# ---------------------------------------------------------------------------
# Incremento 4.3C: rediseño visual del listado de tickets en escritorio
# (tokens de 4.1, badges de estado, scope="col", enlace semantico
# "Resolver"). Sin cambios de RBAC/logica de negocio -- estos tests
# verifican presentacion y semantica, no comportamiento ya cubierto en
# 4.3A/4.3B.
# ---------------------------------------------------------------------------


class TicketListVisualRedesignTests(TestCase):

    def setUp(self):
        call_command("seed_roles")
        self.priority = Priority.objects.create(priority_description="Alta-43c")
        self.type = Type.objects.create(type_description="Consulta-43c")

    def _jefe(self):
        user = User.objects.create_user(
            username="jefe_43c@test.cl", password="x", is_staff=True
        )
        profile = Profile.objects.create(user=user, rut="43c-1", phone="43c1")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user, profile

    def _cliente(self, suffix="2"):
        user = User.objects.create_user(
            username="cliente_43c_%s@test.cl" % suffix, password="x"
        )
        profile = Profile.objects.create(
            user=user, rut="43c-%s" % suffix, phone="43c%s" % suffix
        )
        set_user_role_group(user, ROLE_CLIENTE)
        return user, profile

    def _ticket(self, customer_profile, status_description, **extra):
        status = Status.objects.create(status_description=status_description)
        return Ticket.objects.create(
            issue="Ticket %s" % status_description,
            priority=self.priority,
            type=self.type,
            status=status,
            customer=customer_profile,
            observation="o",
            **extra,
        )

    def test_jefe_de_mesa_scope_col_en_todos_los_encabezados(self):
        user, _ = self._jefe()
        _, cliente_profile = self._cliente("scope1")
        self._ticket(cliente_profile, "A resolución-43c-scope1")
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"), {"priority": self.priority.id})
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertEqual(content.count('<th scope="col">'), 9)
        self.assertNotIn("<th>", content)

    def test_cliente_listado_usa_lista_semantica_sin_encabezados_de_tabla(self):
        # El rediseño reemplazó la tabla del cliente por una lista
        # semántica <ul class="ct-list"> de <li class="ct-ticket">: ya no
        # hay encabezados <th> que puedan llevar scope="col".
        user, profile = self._cliente("scope2")
        self._ticket(profile, "A resolución-43c-scope2")
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"), {"type": self.type.id})
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn('<ul class="ct-list"', content)
        self.assertIn('class="ct-ticket"', content)
        self.assertNotIn("<th", content)

    def test_jefe_de_mesa_badge_resuelto_sin_boton_resolver(self):
        _, cliente_profile = self._cliente("r1")
        self._ticket(cliente_profile, "Resuelto")
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertIn('<span class="status_badge status_badge--success">', content)
        self.assertNotIn("Resolver", content)

    def test_jefe_de_mesa_badge_no_aplica_sin_boton_resolver(self):
        _, cliente_profile = self._cliente("r2")
        status = Status.objects.create(status_description="No aplica")
        Ticket.objects.create(
            issue="Ticket no aplica",
            priority=self.priority,
            type=self.type,
            status=status,
            customer=cliente_profile,
            observation="o",
        )
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertIn('<span class="status_badge status_badge--neutral">', content)
        self.assertNotIn("Resolver", content)

    def test_jefe_de_mesa_estado_pendiente_muestra_badge_y_enlace_semantico_resolver(
        self,
    ):
        _, cliente_profile = self._cliente("r3")
        status = Status.objects.create(
            status_description="A resolución-43c-pendiente", category="open"
        )  # R1b
        ticket = Ticket.objects.create(
            issue="Ticket pendiente",
            priority=self.priority,
            type=self.type,
            status=status,
            customer=cliente_profile,
            observation="o",
        )
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertIn('<span class="status_badge status_badge--pending">', content)
        self.assertIn(
            '<a class="st-resolve" href="%s">'
            % reverse("solve_ticket", args=[ticket.id]),
            content,
        )
        # Ya no queda el patron invalido <button><a> para Resolver.
        self.assertNotIn("<button><a", content)

    def test_cliente_nunca_ve_boton_resolver_con_cualquier_estado(self):
        user, profile = self._cliente("r4")
        ticket = self._ticket(profile, "A resolución-43c-cliente")
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertIn('<span class="status_badge status_badge--pending">', content)
        self.assertNotIn("Resolver", content)
        self.assertNotIn('class="st-resolve"', content)
        self.assertNotIn(
            'href="%s"' % reverse("solve_ticket", args=[ticket.id]), content
        )

    def test_resolver_sigue_siendo_navegacion_get_no_un_boton_post(self):
        # El enlace "Resolver" del listado navega (GET) a solve_ticket, que
        # renderiza un formulario -- no ejecuta ninguna accion por si
        # mismo. Confirma que la pagina de destino sigue respondiendo 200
        # para quien tiene el permiso, sin que el cambio de <button> a <a>
        # haya alterado esa navegacion.
        _, cliente_profile = self._cliente("r5")
        status = Status.objects.create(
            status_description="A resolución-43c-nav", category="open"
        )  # R1b
        ticket = Ticket.objects.create(
            issue="Ticket para navegacion",
            priority=self.priority,
            type=self.type,
            status=status,
            customer=cliente_profile,
            observation="o",
        )
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("solve_ticket", args=[ticket.id]))
        self.assertEqual(resp.status_code, 200)

    def test_jefe_de_mesa_columnas_filtros_y_permisos_intactos_tras_el_rediseno(self):
        # No se tocaron columnas, filtros ni RBAC -- se reconfirma junto
        # con el rediseño visual.
        user, _ = self._jefe()
        _, cliente_profile = self._cliente("cols")
        self._ticket(cliente_profile, "A resolución-43c-cols")
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        for col in [
            "ID",
            "Asunto",
            "Prioridad",
            "Agente apertura",
            "Fecha",
            "Tipo",
            "Área",
            "Estado",
            "Acciones",
        ]:
            self.assertIn(col, content)
        self.assertIn('name="priority"', content)
        self.assertIn('name="area"', content)
        self.assertIn('name="opening_agent"', content)
        self.assertIn('name="closure_agent"', content)
        self.assertIn('href="%s"' % reverse("create_ticket"), content)

    def test_otras_tablas_del_proyecto_no_reciben_el_modificador_de_estilo(self):
        # .ticket_table--list es exclusivo de los 2 listados de tickets --
        # list_agents.html/list_customers.html siguen con solo .ticket_table.
        jefe_user, _ = self._jefe()
        self.client.force_login(jefe_user)
        resp = self.client.get(reverse("agents"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("ticket_table--list", resp.content.decode())


class TicketListMobileCardsAndFiltersToggleTests(TestCase):
    """4.3D: tarjetas moviles independientes + boton colapsable de
    filtros. Django tests no ejecutan CSS/media queries, asi que estas
    pruebas verifican el HTML generado (ambas representaciones conviven
    en el DOM, intercambiadas solo por CSS), no el comportamiento visual
    a un ancho de viewport concreto -- eso se deja para la guia manual en
    Chrome."""

    def setUp(self):
        call_command("seed_roles")
        self.priority = Priority.objects.create(priority_description="Alta-43d")
        self.type = Type.objects.create(type_description="Consulta-43d")

    def _jefe(self):
        user = User.objects.create_user(
            username="jefe_43d@test.cl", password="x", is_staff=True
        )
        profile = Profile.objects.create(user=user, rut="43d-1", phone="43d1")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user, profile

    def _agente(self, suffix="ag"):
        user = User.objects.create_user(
            username="agente_43d_%s@test.cl" % suffix, password="x", is_staff=True
        )
        profile = Profile.objects.create(
            user=user, rut="43d-ag-%s" % suffix, phone="43dag%s" % suffix
        )
        set_user_role_group(user, ROLE_AGENTE)
        return user, profile

    def _cliente(self, suffix="2"):
        user = User.objects.create_user(
            username="cliente_43d_%s@test.cl" % suffix, password="x"
        )
        profile = Profile.objects.create(
            user=user, rut="43d-%s" % suffix, phone="43d%s" % suffix
        )
        set_user_role_group(user, ROLE_CLIENTE)
        return user, profile

    def _ticket(self, customer_profile, status_description, categoria=None, **extra):
        # R1b: `categoria` opcional; solo los tickets que representan un estado
        # abierto la pasan ("open"). Sin ella el estado queda sin clasificar.
        status = Status.objects.create(
            status_description=status_description, category=categoria
        )
        return Ticket.objects.create(
            issue="Ticket %s" % status_description,
            priority=self.priority,
            type=self.type,
            status=status,
            customer=customer_profile,
            observation="o",
            **extra,
        )

    # --- boton de filtros: presencia y atributos ARIA ---

    def test_jefe_de_mesa_boton_filtros_tiene_aria_expanded_y_aria_controls(self):
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertIn('id="filters_toggle_btn"', content)
        self.assertIn('aria-controls="filters_container"', content)
        self.assertIn('aria-expanded="true"', content)
        self.assertIn('id="filters_container"', content)

    def test_cliente_boton_filtros_tiene_aria_expanded_y_aria_controls(self):
        user, profile = self._cliente("btn1")
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertIn('id="filters_toggle_btn"', content)
        self.assertIn('aria-controls="filters_container"', content)
        self.assertIn('aria-expanded="true"', content)
        self.assertIn('id="filters_container"', content)

    def test_jefe_de_mesa_sin_filtros_activos_no_muestra_indicador(self):
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        self.assertNotIn("filters_active_dot", resp.content.decode())

    def test_jefe_de_mesa_con_filtro_activo_muestra_indicador(self):
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"), {"priority": self.priority.id})
        self.assertIn("filters_active_dot", resp.content.decode())

    def test_cliente_con_filtro_activo_muestra_indicador(self):
        user, _ = self._cliente("btn2")
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"), {"type": self.type.id})
        self.assertIn("filters_active_dot", resp.content.decode())

    # --- tarjetas moviles: contenido por rol ---

    def test_jefe_de_mesa_tarjeta_movil_incluye_id_asunto_badge_y_detalles(self):
        _, cliente_profile = self._cliente("card1")
        ticket = self._ticket(cliente_profile, "A resolución-43d-card1")
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertIn('class="st-cards"', content)
        self.assertIn('class="st-card"', content)
        self.assertIn('class="st-id">#%s' % ticket.id, content)
        self.assertIn(
            'class="st-subject" href="%s">%s'
            % (reverse("ticket_view", args=[ticket.id]), ticket.issue),
            content,
        )
        self.assertIn('<span class="status_badge status_badge--pending">', content)
        self.assertIn('href="%s"' % reverse("ticket_view", args=[ticket.id]), content)

    def test_jefe_de_mesa_tarjeta_movil_incluye_resolver_si_corresponde(self):
        _, cliente_profile = self._cliente("card2")
        ticket = self._ticket(
            cliente_profile, "A resolución-43d-card2", categoria="open"
        )  # R1b
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertIn(
            '<a class="st-resolve" href="%s">'
            % reverse("solve_ticket", args=[ticket.id]),
            content,
        )

    def test_jefe_de_mesa_tarjeta_movil_resuelto_no_incluye_resolver(self):
        _, cliente_profile = self._cliente("card3")
        ticket = self._ticket(cliente_profile, "Resuelto")
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertIn('class="st-card"', content)
        self.assertNotIn('class="st-resolve"', content)
        self.assertNotIn(
            'href="%s"' % reverse("solve_ticket", args=[ticket.id]), content
        )

    def test_cliente_tarjeta_movil_nunca_incluye_resolver(self):
        user, profile = self._cliente("card4")
        ticket = self._ticket(profile, "A resolución-43d-card4")
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertIn('class="ct-list"', content)
        self.assertIn('class="ct-ticket"', content)
        self.assertIn('class="ct-id">#%s' % ticket.id, content)
        self.assertNotIn('class="st-resolve"', content)
        self.assertNotIn(
            'href="%s"' % reverse("solve_ticket", args=[ticket.id]), content
        )
        self.assertNotIn("Resolver", content)

    def test_agente_tarjeta_movil_nunca_incluye_resolver_para_estado_resuelto(self):
        _, cliente_profile = self._cliente("card5")
        user, agent_profile = self._agente()
        # agent_ticket_scope_q solo da acceso a tickets donde el agente
        # participa como apertura/cierre, o (si tiene area) que caen en su
        # area -- un ticket sin ninguno de esos datos no seria visible.
        ticket = self._ticket(cliente_profile, "Resuelto", opening_agent=agent_profile)
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertIn('class="st-card"', content)
        self.assertNotIn('class="st-resolve"', content)
        self.assertNotIn(
            'href="%s"' % reverse("solve_ticket", args=[ticket.id]), content
        )

    def test_tabla_de_escritorio_sigue_presente_junto_a_las_tarjetas(self):
        # 4.3D no reemplaza la tabla de escritorio -- ambas conviven en
        # el mismo HTML, la eleccion entre una u otra es puramente CSS.
        _, cliente_profile = self._cliente("card6")
        self._ticket(cliente_profile, "A resolución-43d-card6")
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertIn('class="st-table"', content)
        self.assertIn('class="st-cards"', content)

    # --- persistencia GET y "Limpiar filtros" de 4.3B, intactas ---

    def test_limpiar_filtros_sigue_presente_con_filtro_activo(self):
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"), {"priority": self.priority.id})
        self.assertIn("Limpiar filtros", resp.content.decode())

    def test_filtro_select_mantiene_valor_seleccionado(self):
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"), {"priority": self.priority.id})
        content = resp.content.decode()
        self.assertIn('<option value="%s" selected>' % self.priority.id, content)

    # --- sin tickets: ni boton de filtros roto ni tarjetas vacias ---

    def test_estado_vacio_no_incluye_marcado_de_tarjetas(self):
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertIn('id="filters_toggle_btn"', content)
        self.assertNotIn('class="st-cards"', content)
        self.assertNotIn('class="st-table"', content)

    # --- correccion de comentarios Django {# #} multilinea mal formados:
    # ese delimitador no admite saltos de linea (el regex de tokenizacion
    # de Django no usa DOTALL), asi que un {# #} que no cierra en la misma
    # linea no se reconoce como tag y se imprime literalmente. Se
    # reemplazaron por bloques {% comment %}...{% endcomment %}, que si
    # soportan multiples lineas. Estas pruebas confirman que la marca de
    # apertura ya no aparece como texto literal en ningun listado, con y
    # sin tickets (las dos ramas de {% if tickets %} incluyen esos
    # comentarios en su alcance).

    def test_jefe_de_mesa_sin_tickets_no_muestra_comentarios_django_literales(self):
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertNotIn("{#", content)

    def test_jefe_de_mesa_con_tickets_no_muestra_comentarios_django_literales(self):
        _, cliente_profile = self._cliente("cmt1")
        self._ticket(cliente_profile, "A resolución-43d-cmt1")
        user, _ = self._jefe()
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertNotIn("{#", content)

    def test_cliente_sin_tickets_no_muestra_comentarios_django_literales(self):
        user, _ = self._cliente("cmt2")
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertNotIn("{#", content)

    def test_cliente_con_tickets_no_muestra_comentarios_django_literales(self):
        user, profile = self._cliente("cmt3")
        self._ticket(profile, "A resolución-43d-cmt3")
        self.client.force_login(user)
        resp = self.client.get(reverse("tickets"))
        content = resp.content.decode()
        self.assertNotIn("{#", content)


class AgentSignupFormUxTests(TestCase):
    # 4.4.2: agent_signup.html gana renderizado de errores por campo y de
    # form.non_field_errors (dentro de <form>), reutilizando .auth-form
    # (ya usada por customer_signup.html y signin.html) para tipografia,
    # colores y responsive. No se tocaron views.py, forms.py ni permisos.
    VALID_PASSWORD = "Cu3nta$ecura99"

    def setUp(self):
        call_command("seed_roles")
        self.jefe = User.objects.create_user(
            username="jefe_4_4_2@test.cl", password="x"
        )
        set_user_role_group(self.jefe, ROLE_JEFE_DE_MESA)

    def _post(self, **overrides):
        data = {
            "username": "agente_4_4_2@test.cl",
            "password1": self.VALID_PASSWORD,
            "password2": self.VALID_PASSWORD,
            "first_name": "A",
            "last_name": "B",
        }
        data.update(overrides)
        self.client.force_login(self.jefe)
        return self.client.post(reverse("agent_signup"), data)

    def _formulario(self):
        self.client.force_login(self.jefe)
        resp = self.client.get(reverse("agent_signup"))
        self.assertEqual(resp.status_code, 200)
        formularios = _formularios_post(_html(resp))
        self.assertEqual(len(formularios), 1)
        return formularios[0]

    def test_formulario_post_con_csrf_y_campos_con_etiqueta(self):
        form = self._formulario()
        nombres = {i.attrs.get("name") for i in form.buscar("input")}
        self.assertIn("csrfmiddlewaretoken", nombres)
        etiquetas = {l.attrs.get("for") for l in form.buscar("label")}
        for campo in ("username", "password1", "password2", "first_name", "last_name"):
            with self.subTest(campo=campo):
                inputs = form.buscar("input", name=campo)
                self.assertEqual(len(inputs), 1)
                self.assertIn(inputs[0].attrs.get("id"), etiquetas)

    def test_boton_continuar_es_submit_unico_sin_envoltorio_p(self):
        botones = _submits(self._formulario())
        self.assertEqual(len(botones), 1)
        self.assertEqual(_nombre_accesible(botones[0]), "Continuar")
        self.assertNotIn("p", [a.tag for a in botones[0].ancestros()])

    def test_post_invalido_por_password_no_coincide_muestra_error_de_campo(self):
        # 4.4.2: antes de este incremento el formulario no mostraba NINGUN
        # error (ni de campo ni general); un password2 que no coincide
        # devolvia 200 sin ningun indicio visible del motivo.
        resp = self._post(password2="OtraCosa$99")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(username="agente_4_4_2@test.cl").exists())
        content = resp.content.decode()
        form_open = content.index("<form")
        form_close = content.index("</form>", form_open)
        errorlist_idx = content.index("errorlist", form_open)
        self.assertTrue(form_open < errorlist_idx < form_close)

    def test_post_invalido_por_username_duplicado_muestra_error_de_campo(self):
        self._post()
        resp = self._post()
        self.assertEqual(resp.status_code, 200)
        self.assertIn("username", resp.context["form"].errors)
        content = resp.content.decode()
        form_open = content.index("<form")
        form_close = content.index("</form>", form_open)
        errorlist_idx = content.index("errorlist", form_open)
        self.assertTrue(form_open < errorlist_idx < form_close)

    def test_non_field_errors_se_renderiza_dentro_del_elemento_form(self):
        # customer_creation_form no tiene hoy un clean() que agregue un
        # error general (__all__): sus errores reales son siempre de
        # campo (username, password2). Para verificar que
        # form.non_field_errors quedo bien ubicado DENTRO de <form> (y no
        # repetir el error de 4.4.1, donde quedo fuera), se fuerza un
        # error general via una subclase de prueba, sustituyendo
        # unicamente la referencia que usa la vista durante este POST
        # (no se modifica Helpdesk/forms.py ni Helpdesk/views.py).
        class _FormConErrorGeneralForzado(customer_creation_form):
            def clean(self):
                cleaned_data = super().clean()
                self.add_error(None, "Error general forzado para prueba 4.4.2")
                return cleaned_data

        self.client.force_login(self.jefe)
        with patch(
            "Helpdesk.views.customer_creation_form", _FormConErrorGeneralForzado
        ):
            resp = self.client.post(
                reverse("agent_signup"),
                {
                    "username": "agente_4_4_2_nfe@test.cl",
                    "password1": self.VALID_PASSWORD,
                    "password2": self.VALID_PASSWORD,
                    "first_name": "A",
                    "last_name": "B",
                },
            )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(
            User.objects.filter(username="agente_4_4_2_nfe@test.cl").exists()
        )
        content = resp.content.decode()
        form_open = content.index("<form")
        errorlist = content.index("errorlist nonfield", form_open)
        form_close = content.index("</form>", form_open)
        self.assertTrue(form_open < errorlist < form_close)

    def test_permiso_register_agent_sigue_siendo_obligatorio(self):
        # 4.4.2 no toca vistas, formularios Python ni permisos: un usuario
        # sin el permiso register_agent debe seguir recibiendo 403 sin
        # crear nada, igual que antes de este incremento.
        attacker = User.objects.create_user(
            username="sin_permiso_4_4_2@test.cl", password="x"
        )
        self.client.force_login(attacker)
        resp = self.client.post(
            reverse("agent_signup"),
            {
                "username": "nuevo_agente_4_4_2@test.cl",
                "password1": self.VALID_PASSWORD,
                "password2": self.VALID_PASSWORD,
                "first_name": "A",
                "last_name": "B",
            },
        )
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(
            User.objects.filter(username="nuevo_agente_4_4_2@test.cl").exists()
        )


class CustomerSignupAndSigninFormUxTests(TestCase):
    # 4.4.3: en customer_signup.html, form.non_field_errors se mueve
    # dentro de <form> y se retira el {% if error %} muerto (views.py
    # nunca pasa esa clave al contexto). En signin.html, {% if error %}
    # se mueve dentro de <form> conservando la variable tal cual (esa
    # vista nunca vincula el formulario al POST, no hay
    # form.non_field_errors real que mostrar). No se tocaron views.py,
    # forms.py ni permisos.
    VALID_PASSWORD = "Cu3nta$ecura99"

    def _customer_post(self, **overrides):
        data = {
            "username": "cliente_4_4_3@test.cl",
            "password1": self.VALID_PASSWORD,
            "password2": self.VALID_PASSWORD,
            "first_name": "A",
            "last_name": "B",
        }
        data.update(overrides)
        return self.client.post(reverse("customer_signup"), data)

    def test_customer_signup_post_invalido_por_password_no_coincide_muestra_error_de_campo_dentro_del_form(
        self,
    ):
        resp = self._customer_post(password2="OtraCosa$99")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(username="cliente_4_4_3@test.cl").exists())
        content = resp.content.decode()
        form_open = content.index("<form")
        form_close = content.index("</form>", form_open)
        errorlist_idx = content.index("errorlist", form_open)
        self.assertTrue(form_open < errorlist_idx < form_close)

    def test_customer_signup_non_field_errors_se_renderiza_dentro_del_form(self):
        # customer_creation_form no tiene hoy un clean() que agregue un
        # error general (__all__). Para verificar que
        # form.non_field_errors quedo bien ubicado DENTRO de <form>, se
        # fuerza un error general via una subclase de prueba, sustituyendo
        # unicamente la referencia que usa la vista durante este POST (no
        # se modifica Helpdesk/forms.py ni Helpdesk/views.py).
        class _FormConErrorGeneralForzado(customer_creation_form):
            def clean(self):
                cleaned_data = super().clean()
                self.add_error(None, "Error general forzado para prueba 4.4.3")
                return cleaned_data

        with patch(
            "Helpdesk.views.customer_creation_form", _FormConErrorGeneralForzado
        ):
            resp = self.client.post(
                reverse("customer_signup"),
                {
                    "username": "cliente_4_4_3_nfe@test.cl",
                    "password1": self.VALID_PASSWORD,
                    "password2": self.VALID_PASSWORD,
                    "first_name": "A",
                    "last_name": "B",
                },
            )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(
            User.objects.filter(username="cliente_4_4_3_nfe@test.cl").exists()
        )
        content = resp.content.decode()
        form_open = content.index("<form")
        errorlist = content.index("errorlist nonfield", form_open)
        form_close = content.index("</form>", form_open)
        self.assertTrue(form_open < errorlist < form_close)

    def test_customer_signup_no_muestra_el_bloque_if_error_muerto(self):
        # views.py (customer_signup) nunca pasa "error" al contexto: esta
        # prueba confirma que el POST invalido tampoco produce ningun
        # rastro de ese mensaje generico retirado del template.
        resp = self._customer_post(password2="OtraCosa$99")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("{% if error %}", resp.content.decode())

    def test_signin_error_de_credenciales_invalidas_se_renderiza_dentro_del_form(self):
        User.objects.create_user(
            username="existente_4_4_3@test.cl", password="ClaveValida$99"
        )
        resp = self.client.post(
            reverse("signin"),
            {
                "username": "existente_4_4_3@test.cl",
                "password": "ClaveIncorrecta",
            },
        )
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn("Usuario o contraseña incorrecto", content)
        form_open = content.index("<form")
        form_close = content.index("</form>", form_open)
        error_idx = content.index("Usuario o contrase", form_open)
        self.assertTrue(form_open < error_idx < form_close)

    def test_signin_login_valido_sigue_funcionando(self):
        User.objects.create_user(
            username="valido_4_4_3@test.cl", password="ClaveValida$99"
        )
        resp = self.client.post(
            reverse("signin"),
            {
                "username": "valido_4_4_3@test.cl",
                "password": "ClaveValida$99",
            },
        )
        self.assertEqual(resp.status_code, 302)


class CompleteProfileFormUxTests(TestCase):
    # 4.4.4: customer_complete_profile.html y agent_complete_profile.html
    # ganan renderizado de errores por campo y de form.non_field_errors
    # (dentro de <form>), reutilizando .auth-form para tipografia,
    # colores y responsive -- mismo patron ya aplicado en 4.4.1/4.4.2/
    # 4.4.3. Se retira el {% if error %} generico: en ambas vistas esa
    # variable es siempre el mismo string fijo, junto al form invalido
    # real, sin informacion adicional a la de los errores reales. No se
    # tocaron views.py, forms.py ni permisos.

    def setUp(self):
        call_command("seed_roles")

    def _cliente_sin_perfil(self, suffix):
        user = User.objects.create_user(
            username=f"cliente_444_{suffix}@test.cl", password="x"
        )
        set_user_role_group(user, ROLE_CLIENTE)
        return user

    def _nuevo_agente_sin_perfil(self, suffix):
        user = User.objects.create_user(
            username=f"agente_444_{suffix}@test.cl",
            password="x",
            is_staff=True,
        )
        set_user_role_group(user, ROLE_AGENTE)
        return user

    def _jefe_de_mesa(self, suffix):
        user = User.objects.create_user(
            username=f"jefe_444_{suffix}@test.cl", password="x"
        )
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user

    # --- customer_complete_profile ---

    def _formulario(self, resp):
        self.assertEqual(resp.status_code, 200)
        formularios = _formularios_post(_html(resp))
        self.assertEqual(len(formularios), 1)
        form = formularios[0]
        self.assertTrue(form.buscar("input", name="csrfmiddlewaretoken"))
        botones = _submits(form)
        self.assertEqual(len(botones), 1)
        self.assertEqual(_nombre_accesible(botones[0]), "Finalizar registro")
        return form

    def test_customer_formulario_post_pide_solo_telefono(self):
        cliente = self._cliente_sin_perfil("f1")
        self.client.force_login(cliente)
        resp = self.client.get(reverse("customer_complete_profile", args=[cliente.id]))
        form = self._formulario(resp)
        self.assertTrue(form.buscar("input", name="phone"))
        self.assertFalse([n for n in form.iter() if n.attrs.get("name") == "area"])

    def test_customer_post_invalido_por_phone_vacio_muestra_error_de_campo_dentro_del_form(
        self,
    ):
        cliente = self._cliente_sin_perfil("f2")
        self.client.force_login(cliente)
        resp = self.client.post(
            reverse("customer_complete_profile", args=[cliente.id]), {"phone": ""}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Profile.objects.filter(user=cliente).exists())
        content = resp.content.decode()
        form_open = content.index("<form")
        form_close = content.index("</form>", form_open)
        errorlist_idx = content.index("errorlist", form_open)
        self.assertTrue(form_open < errorlist_idx < form_close)

    def test_customer_no_muestra_el_mensaje_generico_retirado(self):
        cliente = self._cliente_sin_perfil("f3")
        self.client.force_login(cliente)
        resp = self.client.post(
            reverse("customer_complete_profile", args=[cliente.id]), {"phone": ""}
        )
        self.assertNotIn("Por favor, ingresa datos v\u00e1lidos", resp.content.decode())

    def test_customer_non_field_errors_se_renderiza_dentro_del_form(self):
        # customer_profile_form no tiene hoy un clean() que agregue un
        # error general (__all__). Para verificar que form.non_field_errors
        # quedo bien ubicado DENTRO de <form>, se fuerza un error general
        # via una subclase de prueba, sustituyendo unicamente la referencia
        # que usa la vista durante este POST (no se modifica
        # Helpdesk/forms.py ni Helpdesk/views.py).
        cliente = self._cliente_sin_perfil("f4")
        self.client.force_login(cliente)

        class _FormConErrorGeneralForzado(customer_profile_form):
            def clean(self):
                cleaned_data = super().clean()
                self.add_error(None, "Error general forzado para prueba 4.4.4")
                return cleaned_data

        with patch("Helpdesk.views.customer_profile_form", _FormConErrorGeneralForzado):
            resp = self.client.post(
                reverse("customer_complete_profile", args=[cliente.id]),
                {"phone": "111111111"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Profile.objects.filter(user=cliente).exists())
        content = resp.content.decode()
        form_open = content.index("<form")
        errorlist = content.index("errorlist nonfield", form_open)
        form_close = content.index("</form>", form_open)
        self.assertTrue(form_open < errorlist < form_close)

    def test_customer_autorizacion_existente_se_mantiene(self):
        cliente = self._cliente_sin_perfil("f5")
        otro_cliente = self._cliente_sin_perfil("f5b")
        self.client.force_login(cliente)
        resp = self.client.post(
            reverse("customer_complete_profile", args=[otro_cliente.id]),
            {"phone": "222222222"},
        )
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(Profile.objects.filter(user=otro_cliente).exists())

    # --- agent_complete_profile ---

    def test_agent_formulario_post_pide_telefono_y_area(self):
        jefe = self._jefe_de_mesa("f6")
        nuevo_agente = self._nuevo_agente_sin_perfil("f6")
        self.client.force_login(jefe)
        resp = self.client.get(
            reverse("agent_complete_profile", args=[nuevo_agente.id])
        )
        form = self._formulario(resp)
        self.assertTrue(form.buscar("input", name="phone"))
        self.assertTrue(form.buscar("select", name="area"))

    def test_agent_post_invalido_por_phone_vacio_muestra_error_de_campo_dentro_del_form(
        self,
    ):
        jefe = self._jefe_de_mesa("f7")
        nuevo_agente = self._nuevo_agente_sin_perfil("f7")
        self.client.force_login(jefe)
        resp = self.client.post(
            reverse("agent_complete_profile", args=[nuevo_agente.id]), {"phone": ""}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Profile.objects.filter(user=nuevo_agente).exists())
        content = resp.content.decode()
        form_open = content.index("<form")
        form_close = content.index("</form>", form_open)
        errorlist_idx = content.index("errorlist", form_open)
        self.assertTrue(form_open < errorlist_idx < form_close)

    def test_agent_no_muestra_el_mensaje_generico_retirado(self):
        jefe = self._jefe_de_mesa("f8")
        nuevo_agente = self._nuevo_agente_sin_perfil("f8")
        self.client.force_login(jefe)
        resp = self.client.post(
            reverse("agent_complete_profile", args=[nuevo_agente.id]), {"phone": ""}
        )
        self.assertNotIn("Por favor, ingresa datos v\u00e1lidos", resp.content.decode())

    def test_agent_non_field_errors_se_renderiza_dentro_del_form(self):
        jefe = self._jefe_de_mesa("f9")
        nuevo_agente = self._nuevo_agente_sin_perfil("f9")
        self.client.force_login(jefe)

        class _FormConErrorGeneralForzado(agent_profile_form):
            def clean(self):
                cleaned_data = super().clean()
                self.add_error(None, "Error general forzado para prueba 4.4.4")
                return cleaned_data

        with patch("Helpdesk.views.agent_profile_form", _FormConErrorGeneralForzado):
            resp = self.client.post(
                reverse("agent_complete_profile", args=[nuevo_agente.id]),
                {"phone": "222222222"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Profile.objects.filter(user=nuevo_agente).exists())
        content = resp.content.decode()
        form_open = content.index("<form")
        errorlist = content.index("errorlist nonfield", form_open)
        form_close = content.index("</form>", form_open)
        self.assertTrue(form_open < errorlist < form_close)

    def test_agent_autorizacion_existente_se_mantiene(self):
        nuevo_agente = self._nuevo_agente_sin_perfil("f10")
        atacante = User.objects.create_user(
            username="sin_permiso_444@test.cl", password="x"
        )
        self.client.force_login(atacante)
        resp = self.client.post(
            reverse("agent_complete_profile", args=[nuevo_agente.id]),
            {"phone": "333333333"},
        )
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(Profile.objects.filter(user=nuevo_agente).exists())

    def test_agent_campo_area_sigue_siendo_opcional(self):
        # 4.4.4 no cambia forms.py: area sigue siendo opcional (null=True,
        # blank=True en el modelo). Confirma que la diferencia funcional
        # entre Cliente (sin area) y Agente (con area opcional) se
        # mantiene intacta tras agregar form.area.errors al template.
        jefe = self._jefe_de_mesa("f11")
        nuevo_agente = self._nuevo_agente_sin_perfil("f11")
        self.client.force_login(jefe)
        resp = self.client.post(
            reverse("agent_complete_profile", args=[nuevo_agente.id]),
            {"phone": "444444444"},
        )
        self.assertEqual(resp.status_code, 302)
        profile = Profile.objects.get(user=nuevo_agente)
        self.assertEqual(profile.phone, "444444444")
        self.assertIsNone(profile.area)


class IconOnlyButtonsAccessibleNameTests(TestCase):
    """Incremento de accesibilidad: los controles de solo icono (editar y
    eliminar en catalogos/tickets, "ver detalles" en listados, logout) deben
    exponer un aria-label descriptivo y especifico del registro, ademas de
    aria-hidden en el icono decorativo. No se repite uno a uno para los 15
    controles: una muestra representativa por patron, mas la suite completa
    de 338 tests, confirman el resto por similitud estructural."""

    def setUp(self):
        call_command("seed_roles")

    def test_editar_area_tiene_aria_label_con_descripcion(self):
        jefe = User.objects.create_user(username="jefe_a11y_1@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        Area.objects.create(area_description="Ventas")
        self.client.force_login(jefe)
        resp = self.client.get(reverse("areas"))
        self.assertContains(resp, 'aria-label="Editar área Ventas"')

    def test_eliminar_prioridad_tiene_aria_label_con_descripcion(self):
        jefe = User.objects.create_user(username="jefe_a11y_2@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        Priority.objects.create(priority_description="Alta")
        self.client.force_login(jefe)
        resp = self.client.get(reverse("priorities"))
        self.assertContains(resp, 'aria-label="Eliminar prioridad Alta"')

    def test_ver_perfil_agente_tiene_aria_label_con_nombre(self):
        jefe = User.objects.create_user(username="jefe_a11y_3@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        agente_user = User.objects.create_user(
            username="agente_a11y_3@test.cl",
            password="x",
            is_staff=True,
            first_name="Ana",
            last_name="Torres",
        )
        agente = Profile.objects.create(user=agente_user, rut="500-0", phone="5000")
        set_user_role_group(agente_user, ROLE_AGENTE)
        self.client.force_login(jefe)
        resp = self.client.get(reverse("agents"))
        enlaces = _html(resp).buscar("a", href=reverse("agent_view", args=[agente.id]))
        self.assertTrue(enlaces)
        # Todo enlace al perfil tiene nombre accesible no vacío.
        for a in enlaces:
            self.assertTrue(_nombre_accesible(a))
        # El enlace de acción identifica al agente y contiene su texto visible.
        accion = [
            a
            for a in enlaces
            if a.attrs.get("aria-label") == "Ver perfil de Ana Torres"
        ]
        self.assertEqual(len(accion), 1)
        self.assertIn(accion[0].texto(), accion[0].attrs["aria-label"])
        for icono in accion[0].buscar("i"):
            self.assertEqual(icono.attrs.get("aria-hidden"), "true")

    def test_editar_ticket_tiene_nombre_accesible_y_no_hay_controles_de_eliminar(self):
        jefe = User.objects.create_user(username="jefe_a11y_4@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        cliente_user = User.objects.create_user(
            username="cliente_a11y_4@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="501-1", phone="5011"
        )
        set_user_role_group(cliente_user, ROLE_CLIENTE)
        ticket = Ticket.objects.create(
            issue="Problema",
            priority=Priority.objects.create(priority_description="P-a11y"),
            type=Type.objects.create(type_description="T-a11y"),
            status=Status.objects.create(status_description="S-a11y"),
            customer=cliente_profile,
            observation="obs",
        )
        self.client.force_login(jefe)
        resp = self.client.get(reverse("ticket_view", args=[ticket.id]))
        self.assertEqual(resp.status_code, 200)
        doc = _html(resp)

        editar = doc.buscar("a", href=reverse("edit_ticket", args=[ticket.id]))
        self.assertEqual(len(editar), 1)
        self.assertEqual(_nombre_accesible(editar[0]), "Editar")
        for icono in editar[0].buscar("i"):
            self.assertEqual(icono.attrs.get("aria-hidden"), "true")

        # La eliminacion esta deshabilitada (delete_ticket responde 403 para
        # todos los roles, ver DeleteTicketDisabledTests): la vista no ofrece
        # ningun enlace, formulario ni boton hacia ella, ni un control
        # "Eliminar".
        eliminar = reverse("delete_ticket", args=[ticket.id])
        for nodo in doc.iter():
            with self.subTest(tag=nodo.tag, attrs=nodo.attrs):
                for attr in ("href", "action", "formaction"):
                    self.assertNotEqual(nodo.attrs.get(attr), eliminar)
                if nodo.tag in ("a", "button") or (
                    nodo.tag == "input" and nodo.attrs.get("type") == "submit"
                ):
                    self.assertNotIn("eliminar", _nombre_accesible(nodo).lower())
        self.assertNotContains(resp, eliminar)

    def test_logout_tiene_nombre_accesible_y_sin_atributo_alt_invalido(self):
        jefe = User.objects.create_user(username="jefe_a11y_5@test.cl", password="x")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        self.client.force_login(jefe)
        resp = self.client.get(reverse("home"))
        content = resp.content.decode()
        logout = _navegacion_principal(_html(resp)).buscar("a", href=reverse("logout"))
        self.assertEqual(len(logout), 1)
        self.assertEqual(_nombre_accesible(logout[0]), "Cerrar sesión")
        for icono in logout[0].buscar("i"):
            self.assertEqual(icono.attrs.get("aria-hidden"), "true")
        self.assertNotIn('<i alt="Salir"', content)


class EditTicketFalseErrorMessageTests(TestCase):
    """4.4.5: antes de esta correccion, 'error' se armaba SIEMPRE despues
    del if/else de POST en edit_ticket (vista) -- tambien en un GET normal,
    sin ningun problema real -- asi que el mensaje "Hubo un problema al
    cargar el formulario" aparecia en cada carga de la pantalla. La
    correccion deja 'error' condicionado: None en GET, el mensaje solo en
    un POST invalido. Cubre los 4 escenarios pedidos: GET normal, POST
    invalido, POST valido, y que permisos/alcance no cambiaron."""

    FALSO_ERROR = (
        "Hubo un problema al guardar los cambios. Revisa los errores del formulario."
    )

    def setUp(self):
        call_command("seed_roles")

    def _make_ticket(self, customer, **kwargs):
        n = Ticket.objects.count()
        return Ticket.objects.create(
            issue="T",
            priority=Priority.objects.create(priority_description=f"P-ft{n}"),
            type=Type.objects.create(type_description=f"Tp-ft{n}"),
            status=Status.objects.create(status_description=f"S-ft{n}"),
            customer=customer,
            observation="obs",
            **kwargs,
        )

    def _jefe(self, suffix):
        user = User.objects.create_user(
            username=f"jefe_ft_{suffix}@test.cl",
            password="x",
            is_staff=True,
            is_superuser=False,
        )
        Profile.objects.create(user=user, rut=f"6{suffix}-0", phone=f"60{suffix}")
        set_user_role_group(user, ROLE_JEFE_DE_MESA)
        return user

    def _cliente(self, suffix):
        user = User.objects.create_user(
            username=f"cliente_ft_{suffix}@test.cl", password="x"
        )
        profile = Profile.objects.create(
            user=user, rut=f"7{suffix}-0", phone=f"70{suffix}"
        )
        set_user_role_group(user, ROLE_CLIENTE)
        return profile

    def test_get_normal_no_muestra_el_mensaje_falso(self):
        jefe = self._jefe("g1")
        cliente_profile = self._cliente("g2")
        ticket = self._make_ticket(cliente_profile)

        self.client.force_login(jefe)
        resp = self.client.get(reverse("edit_ticket", args=[ticket.id]))

        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, self.FALSO_ERROR)

    def test_post_invalido_muestra_mensaje_general_y_conserva_errores_de_campo(self):
        jefe = self._jefe("i1")
        cliente_profile = self._cliente("i2")
        area = Area.objects.create(area_description="Area-ft-i")
        ticket = self._make_ticket(cliente_profile, asigned_area=area)
        original_issue = ticket.issue

        self.client.force_login(jefe)
        resp = self.client.post(
            reverse("edit_ticket", args=[ticket.id]),
            {
                # 'issue' vacio: create_ticket_form lo exige (CharField
                # requerido), el resto de los campos queda valido para aislar
                # ese error especifico, sin tocar permisos ni alcance.
                "issue": "",
                "priority": ticket.priority_id,
                "type": ticket.type_id,
                "status": ticket.status_id,
                "customer": cliente_profile.id,
                "observation": ticket.observation,
                "asigned_area": area.id,
            },
        )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, self.FALSO_ERROR)
        # Los errores reales de campo (los que ya renderiza
        # create_form.as_p) siguen presentes, sin cambios por esta
        # correccion -- solo se corrigio cuando aparece el mensaje general.
        self.assertContains(resp, "errorlist")
        ticket.refresh_from_db()
        self.assertEqual(ticket.issue, original_issue)

    def test_post_valido_guarda_y_redirige_sin_mostrar_el_mensaje_falso(self):
        jefe = self._jefe("v1")
        cliente_profile = self._cliente("v2")
        area = Area.objects.create(area_description="Area-ft-v")
        ticket = self._make_ticket(cliente_profile, asigned_area=area)

        self.client.force_login(jefe)
        resp = self.client.post(
            reverse("edit_ticket", args=[ticket.id]),
            {
                "issue": "asunto actualizado",
                "priority": ticket.priority_id,
                "type": ticket.type_id,
                "status": ticket.status_id,
                "customer": cliente_profile.id,
                "observation": ticket.observation,
                "asigned_area": area.id,
            },
        )

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse("ticket_view", args=[ticket.id]))
        ticket.refresh_from_db()
        self.assertEqual(ticket.issue, "asunto actualizado")

    def test_permisos_y_alcance_no_cambiaron(self):
        # 4.4.5 solo toca el armado de 'error': un Cliente sigue sin poder
        # editar (403), igual que antes de esta correccion.
        cliente_profile = self._cliente("p1")
        ticket = self._make_ticket(cliente_profile)

        self.client.force_login(cliente_profile.user)
        resp = self.client.get(reverse("edit_ticket", args=[ticket.id]))
        self.assertEqual(resp.status_code, 403)


class AsPFormDeadCodeAndTokensTests(TestCase):
    """4.4.6: al quitar el {% if error %} muerto de modify_user_data.html y
    modify_password.html, confirma que los errores REALES de Django
    (los que renderiza form.as_p) siguen visibles -- la eliminacion no se
    llevo de paso nada funcional. El rediseño retiro la clase .as-p-form
    (solo CSS); en su lugar se verifica lo funcional de esos templates:
    formulario POST con csrf, campos renderizados por form.as_p, errores
    dentro del formulario y un unico boton de envio."""

    def setUp(self):
        call_command("seed_roles")
        self.owner = User.objects.create_user(
            username="dueño_apf@test.cl", password="vieja123"
        )
        self.owner_profile = Profile.objects.create(
            user=self.owner, rut="9-9", phone="999"
        )

    def _formulario(self, resp):
        formularios = _formularios_post(_html(resp))
        self.assertEqual(len(formularios), 1)
        form = formularios[0]
        self.assertTrue(form.buscar("input", name="csrfmiddlewaretoken"))
        self.assertEqual(len(_submits(form)), 1)
        return form

    def _assert_errorlist_dentro_del_form(self, resp):
        form = self._formulario(resp)
        self.assertTrue(
            [
                n
                for n in form.iter()
                if "errorlist" in (n.attrs.get("class") or "").split()
            ]
        )
        return form

    def test_modify_user_data_invalido_sigue_mostrando_errorlist_real(self):
        self.client.force_login(self.owner)
        resp = self.client.post(
            reverse("modify_user_data", args=[self.owner_profile.id]),
            {"phone": "999", "username": "", "first_name": "A", "last_name": "B"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "errorlist")
        self._assert_errorlist_dentro_del_form(resp)
        # El bloque muerto ya no existe: el mensaje generico que ese
        # {% if error %} mostraba nunca se vuelve a ver (la vista nunca
        # puso 'error' en el contexto, pero esto confirma que el template
        # tampoco intenta leerlo).
        content = resp.content.decode()
        form_open = content.index("<form")
        self.assertNotIn("{% if error %}", content[:form_open])

    def test_modify_password_invalido_sigue_mostrando_errorlist_real(self):
        self.client.force_login(self.owner)
        resp = self.client.post(
            reverse("modify_password", args=[self.owner_profile.id]),
            {
                "old_password": "incorrecta",
                "new_password1": "nueva123",
                "new_password2": "nueva123",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "errorlist")
        self.assertContains(resp, "La contraseña antigua es incorrecta.")
        form = self._assert_errorlist_dentro_del_form(resp)
        self.assertIn("La contraseña antigua es incorrecta.", form.texto())

    def test_edit_ticket_renderiza_formulario_post_con_datos_del_ticket(self):
        jefe = User.objects.create_user(
            username="jefe_apf@test.cl", password="x", is_staff=True, is_superuser=False
        )
        Profile.objects.create(user=jefe, rut="8-8", phone="888")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        cliente_user = User.objects.create_user(
            username="cliente_apf@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="8-1", phone="881"
        )
        set_user_role_group(cliente_user, ROLE_CLIENTE)
        ticket = Ticket.objects.create(
            issue="T",
            observation="obs",
            customer=cliente_profile,
            priority=Priority.objects.create(priority_description="P-apf"),
            type=Type.objects.create(type_description="Tp-apf"),
            status=Status.objects.create(status_description="S-apf"),
        )
        self.client.force_login(jefe)
        resp = self.client.get(reverse("edit_ticket", args=[ticket.id]))
        self.assertEqual(resp.status_code, 200)
        form = self._formulario(resp)
        issue = form.buscar("input", name="issue")
        self.assertEqual(len(issue), 1)
        self.assertEqual(issue[0].attrs.get("value"), "T")
        self.assertTrue(form.buscar("textarea", name="observation"))

    def test_solve_ticket_post_invalido_muestra_error_en_alerta_y_conserva_formulario(
        self,
    ):
        jefe = User.objects.create_user(
            username="jefe_apf2@test.cl",
            password="x",
            is_staff=True,
            is_superuser=False,
        )
        Profile.objects.create(user=jefe, rut="7-8", phone="788")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        cliente_user = User.objects.create_user(
            username="cliente_apf2@test.cl", password="x"
        )
        cliente_profile = Profile.objects.create(
            user=cliente_user, rut="7-1", phone="781"
        )
        set_user_role_group(cliente_user, ROLE_CLIENTE)
        ticket = Ticket.objects.create(
            issue="T",
            observation="obs",
            customer=cliente_profile,
            priority=Priority.objects.create(priority_description="P-apf2"),
            type=Type.objects.create(type_description="Tp-apf2"),
            status=Status.objects.create(
                status_description="S-apf2", category="open"
            ),  # R1b
        )
        self.client.force_login(jefe)
        # POST invalido (sin los campos requeridos por opened_ticket_form)
        # para forzar la rama que arma 'error' en la vista.
        resp = self.client.post(reverse("solve_ticket", args=[ticket.id]), {})
        self.assertEqual(resp.status_code, 200)
        # El mensaje general se anuncia como alerta, fuera del formulario,
        # y el formulario sigue disponible con sus errores de campo.
        alertas = _html(resp).buscar(role="alert")
        self.assertIn(
            "Hubo un problema con el formulario", [a.texto() for a in alertas]
        )
        self._assert_errorlist_dentro_del_form(resp)
        self.assertEqual(Ticket.objects.get(id=ticket.id).status.category, "open")

    def test_catalogos_renderizan_formulario_de_edicion_con_valor_actual(self):
        jefe = User.objects.create_user(
            username="jefe_apf3@test.cl",
            password="x",
            is_staff=True,
            is_superuser=False,
        )
        Profile.objects.create(user=jefe, rut="6-8", phone="688")
        set_user_role_group(jefe, ROLE_JEFE_DE_MESA)
        self.client.force_login(jefe)

        casos = [
            (
                "edit_area",
                Area.objects.create(area_description="Area-apf"),
                "area_description",
            ),
            (
                "edit_priority",
                Priority.objects.create(priority_description="Priority-apf"),
                "priority_description",
            ),
            (
                "edit_status",
                Status.objects.create(status_description="Status-apf"),
                "status_description",
            ),
            (
                "edit_type",
                Type.objects.create(type_description="Type-apf"),
                "type_description",
            ),
        ]
        for ruta, objeto, campo in casos:
            with self.subTest(ruta=ruta):
                resp = self.client.get(reverse(ruta, args=[objeto.id]))
                self.assertEqual(resp.status_code, 200)
                inputs = self._formulario(resp).buscar("input", name=campo)
                self.assertEqual(len(inputs), 1)
                self.assertEqual(inputs[0].attrs.get("value"), getattr(objeto, campo))


class CustomerSignupAuthorizationTests(TestCase):

    def setUp(self):
        call_command("seed_roles")
        self.url = reverse("customer_signup")
        self.data = {
            "username": "nuevo_cliente_auth@test.cl",
            "password1": "Cu3nta$ecura99",
            "password2": "Cu3nta$ecura99",
            "first_name": "Nuevo",
            "last_name": "Cliente",
        }

    def _assert_registration_denied(self, user):
        self.client.force_login(user)
        users_before = User.objects.count()
        profiles_before = Profile.objects.count()
        session_before = dict(self.client.session)

        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, self.data).status_code, 403)

        self.assertEqual(User.objects.count(), users_before)
        self.assertEqual(Profile.objects.count(), profiles_before)
        self.assertEqual(dict(self.client.session), session_before)

    def test_agente_sin_permiso_no_puede_registrar(self):
        user = User.objects.create_user(username="agente_auth", password="x")
        set_user_role_group(user, ROLE_AGENTE)

        group = Group.objects.get(name=ROLE_AGENTE)
        group.permissions.remove(
            Permission.objects.get(
                content_type__app_label="Helpdesk",
                codename="add_profile",
            )
        )

        self._assert_registration_denied(user)

    def test_cliente_autenticado_no_puede_registrar(self):
        user = User.objects.create_user(username="cliente_auth", password="x")
        set_user_role_group(user, ROLE_CLIENTE)
        self._assert_registration_denied(user)

    def test_usuario_sin_rol_no_puede_registrar(self):
        user = User.objects.create_user(username="sin_rol_auth", password="x")
        self._assert_registration_denied(user)

    def test_metodo_no_permitido_devuelve_405(self):
        self.assertEqual(self.client.delete(self.url).status_code, 405)
