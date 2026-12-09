from django.contrib.auth.models import Group, Permission, User
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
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

from .helpers import (
    _hrefs,
    _html,
    _navegacion_principal,
)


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
