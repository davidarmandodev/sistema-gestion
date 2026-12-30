# Sistema Gestión

Aplicación web de gestión de inventario y ventas. Permite administrar usuarios y productos, registrar ventas con control de existencias y consultar indicadores según el rol de acceso.

Proyecto demostrativo de portafolio: muestra autenticación por roles, operaciones CRUD, API REST, transacciones en MySQL, inventario y dashboards con gráficas.

## Capturas de la aplicación

### Panel ejecutivo

![Panel ejecutivo con indicadores de usuarios, productos, ventas e inventario](docs/screenshots/dashboard-ejecutivo.png)

### Registro de ventas

![Formulario para registrar una venta y actividad reciente](docs/screenshots/ventas.png)

### Productos e inventario

![Catálogo de productos con precio, stock y acciones de administración](docs/screenshots/productos-inventario.png)

### Gráficas

![Gráficas de ventas por usuario y distribución de productos vendidos](docs/screenshots/graficas.png)

### Reporte de productos más vendidos

![Reporte de productos ordenado por unidades vendidas](docs/screenshots/productos-mas-vendidos.png)

## Tecnologías

- Python, Flask, Jinja2 y MySQL 8.4
- Bootstrap 5 y JavaScript Fetch API
- Docker y Docker Compose

## Inicio rápido

Requisitos: Docker Desktop y Docker Compose.

En una instalación nueva, copia `.env.example` como `.env` y reemplaza sus valores por claves aleatorias. `.env` está excluido de Git.

```bash
docker compose up --build
```

Abre [http://localhost:5000](http://localhost:5000). Para detener el sistema, usa `Ctrl+C`; para apagar los servicios, ejecuta `docker compose down`.

La primera inicialización de MySQL carga los scripts de `database/` y los datos de demostración. El volumen `mysql_data` conserva la base aunque se recree el contenedor web. Los scripts de inicialización solo se ejecutan cuando MySQL crea una base nueva.

## Usuarios de demostración

| Rol | Correo | Contraseña inicial |
| --- | --- | --- |
| Administrador | `admin@sistemagestion.com` | `1234` |
| Supervisor | `supervisor@sistemagestion.com` | `1234` |
| Empleado | `empleado@sistemagestion.com` | `1234` |

Las claves del seed son únicamente para demostración. Al iniciar sesión, el sistema migra automáticamente cada clave antigua al formato hash; también amplía el campo de base de datos sin perder datos para guardar los hashes. Las cuentas nuevas requieren mínimo 8 caracteres. Cambia las claves demo antes de publicar una instancia accesible por otras personas.

## Módulos

- **Administrador:** tablero ejecutivo, alta y edición de usuarios, catálogo e inventario, reporte de productos y registro de ventas.
- **Supervisor:** indicadores generales y gráficas de ventas e inventario.
- **Empleado:** registro de ventas y consulta de actividad reciente.
- **Ventas:** cada registro corresponde a un producto; registra quién realizó la operación, conserva el precio unitario, comprueba disponibilidad y descuenta inventario dentro de una transacción MySQL.
- El historial conserva el precio unitario de cada operación; las ventas previas a esta mejora se completan con el precio actual del producto como referencia.
- El registro de inventario guarda saldos iniciales, entradas/salidas por ajustes y salidas por venta; consulta los últimos movimientos autorizados en `GET /api/movimientos_inventario`.
- El reporte detallado de ventas acepta filtros `desde`, `hasta`, `producto_id` y `usuario_id` en `GET /api/reportes/ventas`; se puede descargar en CSV desde `/reportes/ventas.csv` con los mismos parámetros.

## Configuración

Configura `DB_PASSWORD`, `DB_ROOT_PASSWORD` y `SECRET_KEY` en `.env`; usa valores aleatorios distintos y privados. La aplicación se conecta como `sistema_app`, nunca como root. MySQL solo publica el puerto en `127.0.0.1` y guarda sus datos en `mysql_data`. En una base existente, `DB_ROOT_PASSWORD` debe coincidir con la clave root guardada en ese volumen.

## Copias de seguridad

Desde PowerShell, ejecuta `./scripts/backup_mysql.ps1`. El archivo SQL se guarda en `backups/`, carpeta excluida de Git y Docker porque contiene los datos de la base.

## Estructura principal

```text
app.py                  Rutas web/API, autenticación y lógica de negocio
templates/              Interfaz Jinja2
database/               Esquema, datos de ejemplo y vistas SQL
Dockerfile              Imagen de Flask/Gunicorn
docker-compose.yml      Servicios web y MySQL
requirements.txt        Dependencias Python
```

## API principal

- `GET/POST /api/productos`; `PUT/DELETE /api/productos/<id>`
- `GET/POST /api/usuarios`; `PUT/DELETE /api/usuarios/<id>`
- `GET/POST /api/ventas`
- `GET /api/reportes/ventas` (filters: `desde`, `hasta`, `producto_id`, `usuario_id`)
- `GET /reportes/ventas.csv` (same filters; administrator/supervisor)
- `GET /api/dashboard`, `/api/dashboard_ejecutivo`, `/api/ventas_usuario`, `/api/stock`

Las rutas privadas requieren sesión y comprueban el rol correspondiente.
