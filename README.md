# Tiquetera — Helpdesk Management System

Tiquetera es una aplicación web para gestionar incidencias y solicitudes de soporte, desarrollada con Python y Django. Centraliza el registro, seguimiento y resolución de tickets y permite administrar usuarios y catálogos mediante un sistema de control de acceso basado en roles (RBAC).

El proyecto nació como una iniciativa académica para reemplazar el seguimiento de solicitudes mediante planillas Excel. Posteriormente, fue modernizado con énfasis en seguridad, integridad de datos, mantenibilidad, experiencia de usuario y pruebas automatizadas.

**Demo:** [tiquetera.onrender.com](https://tiquetera.onrender.com/)

La versión modernizada descrita en este documento ha sido validada localmente; su despliegue actualizado está pendiente.

## Características principales

- Creación, consulta, edición y resolución de tickets según los permisos del usuario.
- Listados de tickets con filtros y vistas adaptadas a dispositivos móviles.
- Gestión de clientes, agentes y perfiles de usuario.
- Administración de catálogos de prioridades, tipos, estados y áreas.
- Control de acceso basado en grupos y permisos nativos de Django, con restricciones adicionales sobre los recursos accesibles por cada usuario.
- Validación de formularios, restricciones de integridad y protección de relaciones asociadas a tickets.
- Resolución de tickets mediante operaciones transaccionales y pruebas de concurrencia sobre PostgreSQL.
- Interfaz web responsive mediante Django Templates, CSS y JavaScript.

## Capturas de pantalla

### Panel de gestión

![Inicio del Jefe de Mesa](docs/screenshots/home-head.png)

### Gestión de tickets

![Listado de tickets del equipo de soporte](docs/screenshots/agents-tickets.png)

### Resolución de tickets

![Formulario de resolución de tickets](docs/screenshots/solve-ticket.png)

### Administración de usuarios y catálogos

| Gestión de agentes | Gestión de clientes |
| --- | --- |
| ![Gestión de agentes](docs/screenshots/agents-head.png) | ![Gestión de clientes](docs/screenshots/customer-head.png) |

![Configuración de catálogos](docs/screenshots/config-head.png)

<details>
<summary>Ver más pantallas de la aplicación</summary>

### Portal y acceso

| Inicio público | Inicio de sesión |
| --- | --- |
| ![Inicio público](docs/screenshots/home.png) | ![Inicio de sesión](docs/screenshots/login.png) |

| Registro | Inicio con sesión activa |
| --- | --- |
| ![Registro](docs/screenshots/signup.png) | ![Inicio con sesión activa](docs/screenshots/home-logged-in.png) |

| Vista de cliente | Perfil de usuario |
| --- | --- |
| ![Vista de cliente](docs/screenshots/customer.png) | ![Perfil de usuario](docs/screenshots/profile.png) |

</details>

## Stack tecnológico

| Componente | Tecnología |
| --- | --- |
| Lenguaje | Python 3.11 (entorno local validado) |
| Framework | Django 5.2 LTS |
| Frontend | Django Templates, HTML, CSS y JavaScript |
| Persistencia | Django ORM, SQLite y PostgreSQL |
| Autenticación y autorización | Django Auth, Groups y Permissions |
| Archivos estáticos | WhiteNoise |
| Servidor WSGI | Gunicorn |
| Infraestructura de despliegue | Render y Neon PostgreSQL |
| Pruebas | Django TestCase, TransactionTestCase y Docker para PostgreSQL local |
| Control de versiones | Git y GitHub |

## Roles y permisos

| Funcionalidad | Cliente | Agente | Jefe de Mesa |
| --- | --- | --- | --- |
| Crear tickets | Sí | Sí | Sí |
| Consultar tickets | Propios | Dentro de su alcance autorizado | Todos |
| Editar y resolver tickets | No | Según alcance y estado | Según estado y reglas de negocio |
| Registrar clientes | Autorregistro público | Con permiso | Con permiso |
| Consultar clientes | No | Dentro de su alcance autorizado | Todos |
| Registrar agentes | No | No | Con permiso |
| Activar y desactivar usuarios | No | No | Con permiso |
| Administrar catálogos | No | No | Con permisos correspondientes |

La matriz resume el comportamiento previsto de los roles de negocio. Las operaciones también están sujetas a validaciones de estado, permisos efectivos y alcance del recurso. El superusuario de Django se administra por separado y no equivale automáticamente a un Jefe de Mesa.

## Arquitectura

La aplicación sigue el patrón Model–Template–View (MTV) de Django. La lógica de negocio se apoya en módulos específicos para autorización, alcance de tickets y acciones de resolución.

```mermaid
flowchart TD
    U[Navegador] -->|Solicitud HTTP| R[Django URL routing]
    R --> V[Views]
    V --> F[Forms y validaciones]
    V --> A[RBAC y alcance de tickets]
    V --> S[Acciones de tickets]
    V --> M[Models / Django ORM]
    F --> M
    A --> M
    S --> M
    M --> D[(SQLite o PostgreSQL)]
    V --> T[Django Templates]
    T -->|Respuesta HTML| U
```

### Estructura del repositorio

```text
Tiquetera/
├── Helpdesk/
│   ├── management/commands/   # Inicialización y administración de roles
│   ├── migrations/            # Evolución del esquema de datos
│   ├── tests/                 # Suite organizada por dominio funcional
│   ├── admin.py
│   ├── forms.py
│   ├── models.py
│   ├── rbac.py                # Roles y permisos
│   ├── ticket_actions.py      # Acciones de negocio sobre tickets
│   ├── ticket_scope.py        # Alcance de acceso a tickets
│   └── views.py
├── Project/                   # Configuración, URLs y puntos de entrada
├── docs/screenshots/          # Capturas de la aplicación
├── static/                    # CSS, JavaScript, imágenes y fuentes
├── templates/                 # Vistas HTML y componentes reutilizables
├── build.sh                   # Script de construcción y preparación
├── manage.py
├── requirements.txt
└── README.md
```

## Instalación local

Requisitos: Git, Python 3.11 y pip. Docker es opcional para ejecutar las pruebas con PostgreSQL.

### 1. Clonar y preparar el entorno

```powershell
git clone https://github.com/Erive5/Tiquetera.git
cd Tiquetera
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

En Linux o macOS, activa el entorno virtual con `source .venv/bin/activate`.

### 2. Inicializar la base de datos y los permisos

En desarrollo, sin `DATABASE_URL`, se utiliza SQLite.

```bash
python manage.py migrate
python manage.py bootstrap_rbac
```

Para crear el primer Jefe de Mesa, consulta las opciones del comando administrativo:

```bash
python manage.py create_jefe_de_mesa --help
```

Utiliza ese comando con los argumentos correspondientes a tu instalación. Las cuentas de agente se registran mediante un flujo administrativo autorizado y los clientes pueden registrarse desde la interfaz pública. No se distribuyen contraseñas de demostración.

### 3. Ejecutar la aplicación

```bash
python manage.py runserver
```

Abre <http://127.0.0.1:8000/>.

## Pruebas automatizadas

La suite se organiza en módulos que cubren autenticación, RBAC, perfiles, clientes, agentes, tickets, catálogos, filtros, navegación, interfaz, integridad de datos y resolución de tickets.

```bash
python manage.py test Helpdesk -v 1
```

### Resultados de validación local

| Motor | Pruebas descubiertas | Exitosas | Omitidas | Fallos y errores |
| --- | ---: | ---: | ---: | ---: |
| SQLite | 479 | 475 | 4 | 0 |
| PostgreSQL 16 | 479 | 479 | 0 | 0 |

Las cuatro pruebas omitidas en SQLite requieren PostgreSQL para validar comportamientos específicos de concurrencia y transacciones. La suite completa pasó en una instancia PostgreSQL 16 local y aislada mediante Docker.

### Ejecutar con PostgreSQL en Docker

Ejemplo para PowerShell, utilizando un contenedor exclusivamente local y credenciales ficticias de testing:

```powershell
docker run --name tiquetera-postgres-test `
    -e POSTGRES_USER=tiquetera_test `
    -e POSTGRES_PASSWORD=tiquetera_test_local `
    -e POSTGRES_DB=tiquetera_test `
    -p 127.0.0.1:5433:5432 `
    -d postgres:16-alpine

docker exec tiquetera-postgres-test pg_isready -U tiquetera_test -d tiquetera_test
```

Cuando PostgreSQL acepte conexiones, ejecuta:

```powershell
$env:DATABASE_URL = "postgresql://tiquetera_test:tiquetera_test_local@127.0.0.1:5433/tiquetera_test"
try {
    python manage.py shell -c "from django.db import connection; connection.ensure_connection(); print(connection.vendor, connection.settings_dict['HOST'], connection.settings_dict['NAME'])"
    python manage.py test Helpdesk -v 1
} finally {
    Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
    docker stop tiquetera-postgres-test
}
```

Verifica que la conexión corresponda al contenedor local antes de ejecutar la suite. No utilices una base de datos de producción para pruebas. Si el contenedor ya existe, utiliza `docker start tiquetera-postgres-test` en lugar de crearlo nuevamente.

## Seguridad y configuración

- Los permisos se inicializan y sincronizan mediante `bootstrap_rbac`.
- El acceso a recursos se restringe en el servidor; ocultar un botón en la interfaz no sustituye la autorización.
- En Render, `DEBUG` está desactivado y se exige configurar `SECRET_KEY` y `DATABASE_URL`.
- La configuración de producción incluye cookies seguras, protección CSRF, HSTS y protección contra clickjacking. La redirección HTTPS se delega al balanceador de Render.
- Las dependencias se verificaron mediante `pip check` y `pip-audit`; la auditoría realizada durante la modernización no reportó vulnerabilidades conocidas.

La auditoría de dependencias y las pruebas automatizadas no constituyen una certificación integral de seguridad.

### Variables de entorno

| Variable | Uso |
| --- | --- |
| `SECRET_KEY` | Clave secreta de Django. Obligatoria en producción. |
| `DATABASE_URL` | URL de conexión a la base de datos. Obligatoria en producción. |
| `RENDER` | Identifica el entorno de Render y desactiva el modo debug. |
| `RENDER_EXTERNAL_HOSTNAME` | Hostname externo permitido en la configuración de Render. |

No almacenes credenciales reales en el repositorio. El valor de desarrollo de `SECRET_KEY` no debe utilizarse en producción. Las variables deben estar disponibles en el entorno del proceso; el proyecto no carga automáticamente un archivo `.env`.

## Despliegue

El proyecto está configurado para desplegarse como aplicación web en Render y utilizar PostgreSQL en Neon.

El script `build.sh` instala las dependencias, recolecta los archivos estáticos, aplica las migraciones e inicializa los roles y permisos:

```bash
bash build.sh
```

Comando de inicio WSGI:

```bash
gunicorn Project.wsgi:application
```

La carpeta `staticfiles/` se genera durante la construcción y no forma parte del código fuente versionado.

## Autora

**Erika Mejías** — Analista Programadora.

[GitHub](https://github.com/Erive5)
