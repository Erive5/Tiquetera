from django.contrib.auth.models import Group, Permission, User
from django.core.management import call_command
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
