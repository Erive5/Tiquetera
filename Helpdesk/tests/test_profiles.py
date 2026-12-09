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
    _html,
)


# ---------------------------------------------------------------------------
# Incremento 2.2A (bloque prioritario): modify_user_data, modify_password,
# delete_ticket deshabilitado para todos los roles.
# ---------------------------------------------------------------------------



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
