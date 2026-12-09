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
