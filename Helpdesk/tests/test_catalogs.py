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
