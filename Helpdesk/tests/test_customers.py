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
from Helpdesk.models import Area, Priority, Status, Ticket, Type

from .helpers import (
    _hrefs,
    _html,
)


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
