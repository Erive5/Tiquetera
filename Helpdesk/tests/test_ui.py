from unittest.mock import patch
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

from .helpers import (
    _formularios_post,
    _hrefs,
    _html,
    _navegacion_principal,
    _nombre_accesible,
    _submits,
)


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
