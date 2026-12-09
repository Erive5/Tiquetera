from django.contrib.auth.models import Group, Permission, User
from django.core.management import call_command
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
from Helpdesk.models import Area, Priority, Status, Ticket, Type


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
