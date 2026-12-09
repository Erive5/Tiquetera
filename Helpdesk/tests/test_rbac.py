from io import StringIO
from unittest.mock import patch
from django.contrib.auth.models import Group, Permission, User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase
from django.urls import reverse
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
from Helpdesk.models import Area, Priority, Status, Ticket, Type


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
