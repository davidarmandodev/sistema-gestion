import os
import csv
import io
from decimal import Decimal, InvalidOperation
from datetime import date, datetime, time, timedelta
from functools import wraps
from collections.abc import Mapping
from threading import Lock

import mysql.connector
from flask import Flask, Response, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.secret_key = os.environ['SECRET_KEY']

ROLES = ('Administrador', 'Supervisor', 'Empleado')
_schema_lock = Lock()
_schema_ready = False


def conectar_bd():
    global _schema_ready
    configuracion = dict(
        host=os.getenv('DB_HOST', 'mysql'),
        user=os.getenv('DB_USER', 'sistema_app'),
        password=os.environ['DB_PASSWORD'],
        database=os.getenv('DB_NAME', 'sistema_gestion'),
        connection_timeout=5,
    )
    conexion = mysql.connector.connect(**configuracion)
    if not _schema_ready:
        with _schema_lock:
            if not _schema_ready:
                cursor = conexion.cursor()
                lock_adquirido = False
                try:
                    # Serializa la migración aunque Gunicorn tenga varios procesos.
                    cursor.execute('SELECT GET_LOCK(%s, 30)', ('sistema_gestion_schema',))
                    lock_adquirido = cursor.fetchone()[0] == 1
                    if not lock_adquirido:
                        raise RuntimeError('No fue posible adquirir el bloqueo de migración de esquema')

                    cursor.execute('''SELECT CHARACTER_MAXIMUM_LENGTH
                                      FROM INFORMATION_SCHEMA.COLUMNS
                                      WHERE TABLE_SCHEMA=%s AND TABLE_NAME='usuarios'
                                      AND COLUMN_NAME='contrasena' ''',
                                   (configuracion['database'],))
                    longitud_hash = cursor.fetchone()
                    if longitud_hash and longitud_hash[0] < 255:
                        cursor.execute('ALTER TABLE usuarios MODIFY contrasena VARCHAR(255) NOT NULL')

                    cursor.execute('''SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
                                      WHERE TABLE_SCHEMA=%s AND TABLE_NAME='ventas'
                                      AND COLUMN_NAME='precio_unitario' ''',
                                   (configuracion['database'],))
                    if cursor.fetchone()[0] == 0:
                        cursor.execute('ALTER TABLE ventas ADD COLUMN precio_unitario DECIMAL(10,2) NULL')

                    # Los registros previos no guardaban el precio histórico; se usa el precio actual como referencia.
                    cursor.execute('''UPDATE ventas v
                                      JOIN productos p ON p.id_producto=v.id_producto
                                      SET v.precio_unitario=p.precio
                                      WHERE v.precio_unitario IS NULL''')
                    cursor.execute('ALTER TABLE ventas MODIFY precio_unitario DECIMAL(10,2) NOT NULL')

                    cursor.execute('''CREATE TABLE IF NOT EXISTS movimientos_inventario (
                        id_movimiento BIGINT AUTO_INCREMENT PRIMARY KEY,
                        id_producto INT NOT NULL,
                        producto_nombre VARCHAR(100) NOT NULL,
                        id_usuario INT NOT NULL,
                        usuario_nombre VARCHAR(100) NOT NULL,
                        tipo ENUM('INICIAL','VENTA','AJUSTE') NOT NULL,
                        unidades INT NOT NULL,
                        stock_anterior INT NOT NULL,
                        stock_nuevo INT NOT NULL,
                        id_venta INT NULL,
                        motivo VARCHAR(255) NULL,
                        fecha DATETIME DEFAULT CURRENT_TIMESTAMP,
                        INDEX idx_movimientos_fecha (fecha),
                        INDEX idx_movimientos_producto (id_producto)
                    )''')
                    cursor.execute('SELECT COUNT(*) FROM movimientos_inventario')
                    if cursor.fetchone()[0] == 0:
                        cursor.execute("SELECT id_usuario, nombre FROM usuarios WHERE rol='Administrador' ORDER BY id_usuario LIMIT 1")
                        administrador = cursor.fetchone() or (0, 'Sistema')
                        cursor.execute('''INSERT INTO movimientos_inventario
                                          (id_producto, producto_nombre, id_usuario, usuario_nombre, tipo,
                                           unidades, stock_anterior, stock_nuevo, motivo)
                                          SELECT id_producto, nombre, %s, %s, 'INICIAL', stock, 0, stock,
                                                 'Saldo de apertura del control de inventario'
                                          FROM productos''', administrador)
                    conexion.commit()
                    _schema_ready = True
                finally:
                    if lock_adquirido:
                        cursor.execute('SELECT RELEASE_LOCK(%s)', ('sistema_gestion_schema',))
                        cursor.fetchone()
                    cursor.close()
    return conexion


def login_requerido(funcion):
    @wraps(funcion)
    def decorador(*args, **kwargs):
        if 'usuario_id' not in session:
            if request.path.startswith('/api/'):
                return jsonify({'error': 'Debes iniciar sesión'}), 401
            return redirect(url_for('login'))
        return funcion(*args, **kwargs)
    return decorador


def tiene_rol(*roles):
    return session.get('rol') in roles


def acceso_denegado(api=False):
    return (jsonify({'error': 'Acceso denegado'}), 403) if api else ('Acceso denegado', 403)


def validar_producto(datos):
    if not isinstance(datos, Mapping):
        return None, 'Se esperaba un objeto JSON'
    nombre = str(datos.get('nombre', '')).strip()
    try:
        precio = Decimal(str(datos.get('precio', '')))
        stock = int(datos.get('stock', -1))
    except (InvalidOperation, ValueError, TypeError):
        return None, 'Precio y stock deben ser valores válidos'
    if not 2 <= len(nombre) <= 100:
        return None, 'El nombre debe tener entre 2 y 100 caracteres'
    if not precio.is_finite() or precio <= 0 or precio > Decimal('99999999.99'):
        return None, 'El precio debe estar entre 0 y 99.999.999,99'
    if stock < 0 or stock > 2147483647:
        return None, 'El stock debe ser un entero positivo válido'
    return (nombre, precio, stock), None


def validar_usuario(datos, requiere_contrasena=True):
    if not isinstance(datos, Mapping):
        return None, 'Se esperaba un objeto JSON'
    nombre = str(datos.get('nombre', '')).strip()
    correo = str(datos.get('correo', '')).strip().lower()
    contrasena = str(datos.get('contrasena', ''))
    rol = datos.get('rol', 'Empleado')
    if not 2 <= len(nombre) <= 100 or '@' not in correo or len(correo) > 150:
        return None, 'Nombre o correo no válidos'
    if rol not in ROLES:
        return None, 'Rol no válido'
    if requiere_contrasena and len(contrasena) < 8:
        return None, 'La contraseña debe tener al menos 8 caracteres'
    return (nombre, correo, contrasena, rol), None


def json_body():
    return request.get_json(silent=True)


def filtros_ventas(args):
    condiciones, valores = [], []
    try:
        desde = date.fromisoformat(args['desde']) if args.get('desde') else None
        hasta = date.fromisoformat(args['hasta']) if args.get('hasta') else None
        if desde and hasta and hasta < desde:
            return None, None, 'La fecha final debe ser igual o posterior a la inicial'
        if desde:
            condiciones.append('v.fecha >= %s')
            valores.append(datetime.combine(desde, time.min))
        if hasta:
            condiciones.append('v.fecha < %s')
            valores.append(datetime.combine(hasta + timedelta(days=1), time.min))
        for parametro, columna in (('producto_id', 'v.id_producto'), ('usuario_id', 'v.id_usuario')):
            if args.get(parametro):
                identificador = int(args[parametro])
                if identificador < 1:
                    raise ValueError
                condiciones.append(f'{columna}=%s')
                valores.append(identificador)
    except (ValueError, OverflowError):
        return None, None, 'Las fechas o los identificadores del filtro no son válidos'
    return condiciones, valores, None


def consulta_ventas(cursor, condiciones, valores, limite=None):
    sql = '''SELECT v.id_venta, v.fecha, u.nombre AS usuario, p.nombre AS producto,
                    v.cantidad, v.precio_unitario,
                    v.cantidad * v.precio_unitario AS total
             FROM ventas v
             JOIN productos p ON p.id_producto=v.id_producto
             JOIN usuarios u ON u.id_usuario=v.id_usuario'''
    if condiciones:
        sql += ' WHERE ' + ' AND '.join(condiciones)
    sql += ' ORDER BY v.fecha DESC, v.id_venta DESC'
    params = list(valores)
    if limite:
        sql += ' LIMIT %s'
        params.append(limite)
    cursor.execute(sql, params)
    return cursor.fetchall()


@app.get('/')
def inicio():
    if 'usuario_id' in session:
        return redirect(url_for('dashboard_general'))
    return redirect(url_for('login'))


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'GET':
        return render_template('login.html')
    correo = request.form.get('correo', '').strip().lower()
    contrasena = request.form.get('contrasena', '')
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        cursor.execute('SELECT * FROM usuarios WHERE correo=%s', (correo,))
        usuario = cursor.fetchone()
        if not usuario:
            return render_template('login.html', error='Correo o contraseña incorrectos'), 401
        guardada = usuario['contrasena']
        if guardada.startswith(('scrypt:', 'pbkdf2:')):
            valida = check_password_hash(guardada, contrasena)
        else:
            # Migra contraseñas antiguas en texto plano al primer acceso correcto.
            valida = guardada == contrasena
            if valida:
                cursor.execute('UPDATE usuarios SET contrasena=%s WHERE id_usuario=%s',
                               (generate_password_hash(contrasena), usuario['id_usuario']))
                conexion.commit()
        if not valida:
            return render_template('login.html', error='Correo o contraseña incorrectos'), 401
        session.clear()
        session['usuario_id'] = usuario['id_usuario']
        session['usuario'] = usuario['nombre']
        session['rol'] = usuario['rol']
        destino = {'Administrador': 'dashboard_ejecutivo',
                   'Supervisor': 'dashboard_general',
                   'Empleado': 'dashboard_ventas'}
        return redirect(url_for(destino[usuario['rol']]))
    finally:
        cursor.close()
        conexion.close()


@app.get('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


@app.get('/usuarios')
@login_requerido
def obtener_usuarios():
    if not tiene_rol('Administrador'):
        return acceso_denegado()
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        cursor.execute('SELECT id_usuario, nombre, correo, rol FROM usuarios ORDER BY nombre')
        return render_template('usuarios.html', usuarios=cursor.fetchall())
    finally:
        cursor.close()
        conexion.close()


@app.get('/usuarios_api')
@login_requerido
def usuarios_api():
    if not tiene_rol('Administrador'):
        return acceso_denegado()
    return render_template('usuarios_api.html')


@app.route('/api/usuarios', methods=['GET', 'POST'])
@login_requerido
def api_usuarios():
    if not tiene_rol('Administrador'):
        return acceso_denegado(api=True)
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        if request.method == 'GET':
            cursor.execute('SELECT id_usuario, nombre, correo, rol FROM usuarios ORDER BY nombre')
            return jsonify(cursor.fetchall())
        usuario, error = validar_usuario(json_body())
        if error:
            return jsonify({'error': error}), 400
        nombre, correo, contrasena, rol = usuario
        try:
            cursor.execute('INSERT INTO usuarios (nombre, correo, contrasena, rol) VALUES (%s,%s,%s,%s)',
                           (nombre, correo, generate_password_hash(contrasena), rol))
            conexion.commit()
        except mysql.connector.IntegrityError:
            conexion.rollback()
            return jsonify({'error': 'Ya existe un usuario con ese correo'}), 409
        return jsonify({'mensaje': 'Usuario creado correctamente'}), 201
    finally:
        cursor.close()
        conexion.close()


@app.route('/api/usuarios/<int:id>', methods=['PUT', 'DELETE'])
@login_requerido
def api_usuario(id):
    if not tiene_rol('Administrador'):
        return acceso_denegado(api=True)
    conexion = conectar_bd()
    cursor = conexion.cursor()
    try:
        if request.method == 'DELETE':
            cursor.execute('DELETE FROM usuarios WHERE id_usuario=%s', (id,))
            if cursor.rowcount == 0:
                return jsonify({'error': 'Usuario no encontrado'}), 404
            conexion.commit()
            return jsonify({'mensaje': 'Usuario eliminado correctamente'})
        datos = json_body() or {}
        nombre, correo = str(datos.get('nombre', '')).strip(), str(datos.get('correo', '')).strip().lower()
        if not 2 <= len(nombre) <= 100 or '@' not in correo or len(correo) > 150:
            return jsonify({'error': 'Nombre o correo no válidos'}), 400
        cursor.execute('UPDATE usuarios SET nombre=%s, correo=%s WHERE id_usuario=%s', (nombre, correo, id))
        if cursor.rowcount == 0:
            cursor.execute('SELECT id_usuario FROM usuarios WHERE id_usuario=%s', (id,))
            if not cursor.fetchone():
                return jsonify({'error': 'Usuario no encontrado'}), 404
        conexion.commit()
        return jsonify({'mensaje': 'Usuario actualizado correctamente'})
    except mysql.connector.IntegrityError:
        conexion.rollback()
        return jsonify({'error': 'El correo ya pertenece a otro usuario o existen ventas asociadas'}), 409
    finally:
        cursor.close()
        conexion.close()


@app.route('/editar/<int:id>', methods=['GET', 'POST'])
@login_requerido
def editar_usuario(id):
    if not tiene_rol('Administrador'):
        return acceso_denegado()
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        if request.method == 'POST':
            nombre, correo = request.form.get('nombre', '').strip(), request.form.get('correo', '').strip().lower()
            if not 2 <= len(nombre) <= 100 or '@' not in correo:
                return render_template('editar.html', usuario={'id_usuario': id, 'nombre': nombre, 'correo': correo}, error='Nombre o correo no válidos'), 400
            try:
                cursor.execute('UPDATE usuarios SET nombre=%s, correo=%s WHERE id_usuario=%s', (nombre, correo, id))
                conexion.commit()
                return redirect(url_for('obtener_usuarios'))
            except mysql.connector.IntegrityError:
                conexion.rollback()
                return render_template('editar.html', usuario={'id_usuario': id, 'nombre': nombre, 'correo': correo}, error='Ese correo ya está registrado'), 409
        cursor.execute('SELECT id_usuario, nombre, correo, rol FROM usuarios WHERE id_usuario=%s', (id,))
        usuario = cursor.fetchone()
        if not usuario:
            return 'Usuario no encontrado', 404
        return render_template('editar.html', usuario=usuario)
    finally:
        cursor.close()
        conexion.close()


@app.route('/guardar_usuario', methods=['POST'])
@login_requerido
def guardar_usuario():
    if not tiene_rol('Administrador'):
        return acceso_denegado()
    usuario, error = validar_usuario(request.form)
    if error:
        return error, 400
    nombre, correo, contrasena, rol = usuario
    conexion = conectar_bd()
    cursor = conexion.cursor()
    try:
        cursor.execute('INSERT INTO usuarios (nombre, correo, contrasena, rol) VALUES (%s,%s,%s,%s)',
                       (nombre, correo, generate_password_hash(contrasena), rol))
        conexion.commit()
        return redirect(url_for('obtener_usuarios'))
    except mysql.connector.IntegrityError:
        conexion.rollback()
        return 'Ya existe un usuario con ese correo', 409
    finally:
        cursor.close()
        conexion.close()


@app.post('/eliminar/<int:id>')
@login_requerido
def eliminar_usuario(id):
    if not tiene_rol('Administrador'):
        return acceso_denegado()
    conexion = conectar_bd()
    cursor = conexion.cursor()
    try:
        cursor.execute('DELETE FROM usuarios WHERE id_usuario=%s', (id,))
        if cursor.rowcount == 0:
            return 'Usuario no encontrado', 404
        conexion.commit()
        return redirect(url_for('obtener_usuarios'))
    except mysql.connector.IntegrityError:
        conexion.rollback()
        return redirect(url_for('obtener_usuarios') + '?error=ventas')
    finally:
        cursor.close()
        conexion.close()


@app.get('/productos_api')
@login_requerido
def productos_api():
    if not tiene_rol('Administrador'):
        return acceso_denegado()
    return render_template('productos_api.html')


@app.route('/api/productos', methods=['GET', 'POST'])
@login_requerido
def api_productos():
    if not tiene_rol('Administrador'):
        return acceso_denegado(api=True)
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        if request.method == 'GET':
            cursor.execute('SELECT id_producto, nombre, precio, stock FROM productos ORDER BY nombre')
            return jsonify(cursor.fetchall())
        producto, error = validar_producto(json_body())
        if error:
            return jsonify({'error': error}), 400
        cursor.execute('INSERT INTO productos (nombre, precio, stock) VALUES (%s,%s,%s)', producto)
        producto_id = cursor.lastrowid
        cursor.execute('''INSERT INTO movimientos_inventario
                          (id_producto, producto_nombre, id_usuario, usuario_nombre, tipo,
                           unidades, stock_anterior, stock_nuevo, motivo)
                          VALUES (%s,%s,%s,%s,'INICIAL',%s,0,%s,'Existencia inicial del producto')''',
                       (producto_id, producto[0], session['usuario_id'], session['usuario'], producto[2], producto[2]))
        conexion.commit()
        return jsonify({'mensaje': 'Producto creado correctamente'}), 201
    finally:
        cursor.close()
        conexion.close()


@app.route('/api/productos/<int:id>', methods=['PUT', 'DELETE'])
@login_requerido
def api_producto(id):
    if not tiene_rol('Administrador'):
        return acceso_denegado(api=True)
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        if request.method == 'DELETE':
            cursor.execute('DELETE FROM productos WHERE id_producto=%s', (id,))
            if cursor.rowcount == 0:
                return jsonify({'error': 'El producto no existe'}), 404
            conexion.commit()
            return jsonify({'mensaje': 'Producto eliminado correctamente'})
        producto, error = validar_producto(json_body())
        if error:
            return jsonify({'error': error}), 400
        conexion.start_transaction()
        cursor.execute('SELECT stock FROM productos WHERE id_producto=%s FOR UPDATE', (id,))
        anterior = cursor.fetchone()
        if not anterior:
            conexion.rollback()
            return jsonify({'error': 'Producto no encontrado'}), 404
        stock_anterior = anterior['stock']
        cursor.execute('UPDATE productos SET nombre=%s, precio=%s, stock=%s WHERE id_producto=%s', (*producto, id))
        delta = producto[2] - stock_anterior
        if delta:
            cursor.execute('''INSERT INTO movimientos_inventario
                              (id_producto, producto_nombre, id_usuario, usuario_nombre, tipo,
                               unidades, stock_anterior, stock_nuevo, motivo)
                              VALUES (%s,%s,%s,%s,'AJUSTE',%s,%s,%s,'Ajuste manual desde el catálogo')''',
                           (id, producto[0], session['usuario_id'], session['usuario'], delta,
                            stock_anterior, producto[2]))
        conexion.commit()
        return jsonify({'mensaje': 'Producto actualizado correctamente'})
    except mysql.connector.IntegrityError:
        conexion.rollback()
        return jsonify({'error': 'No se puede eliminar un producto que tiene ventas registradas'}), 409
    finally:
        cursor.close()
        conexion.close()


@app.get('/ventas')
@login_requerido
def ventas():
    if not tiene_rol('Administrador', 'Empleado'):
        return acceso_denegado()
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        cursor.execute('SELECT id_producto, nombre, precio, stock FROM productos WHERE stock > 0 ORDER BY nombre')
        productos = cursor.fetchall()
        cursor.execute('''SELECT v.id_venta, v.fecha, v.cantidad, v.cantidad * v.precio_unitario AS total,
                          p.nombre AS producto, u.nombre AS usuario
                          FROM ventas v JOIN productos p ON p.id_producto=v.id_producto
                          JOIN usuarios u ON u.id_usuario=v.id_usuario
                          ORDER BY v.fecha DESC, v.id_venta DESC LIMIT 100''')
        historial = cursor.fetchall()
        return render_template('ventas.html', productos=productos, historial=historial)
    finally:
        cursor.close()
        conexion.close()


@app.route('/api/ventas', methods=['GET', 'POST'])
@login_requerido
def api_ventas():
    if not tiene_rol('Administrador', 'Empleado'):
        return acceso_denegado(api=True)
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        if request.method == 'GET':
            cursor.execute('''SELECT v.id_venta, v.fecha, v.cantidad, v.cantidad*v.precio_unitario AS total,
                              p.nombre AS producto, u.nombre AS usuario
                              FROM ventas v JOIN productos p ON p.id_producto=v.id_producto
                              JOIN usuarios u ON u.id_usuario=v.id_usuario
                              ORDER BY v.fecha DESC, v.id_venta DESC LIMIT 100''')
            return jsonify(cursor.fetchall())
        datos = json_body() or {}
        try:
            producto_id, cantidad = int(datos.get('id_producto', 0)), int(datos.get('cantidad', 0))
        except (TypeError, ValueError):
            return jsonify({'error': 'Producto y cantidad deben ser válidos'}), 400
        if producto_id < 1 or cantidad < 1:
            return jsonify({'error': 'Selecciona un producto y una cantidad mayor que cero'}), 400
        conexion.start_transaction()
        cursor.execute('SELECT precio, stock, nombre FROM productos WHERE id_producto=%s FOR UPDATE', (producto_id,))
        producto = cursor.fetchone()
        if not producto:
            conexion.rollback()
            return jsonify({'error': 'Producto no encontrado'}), 404
        if producto['stock'] < cantidad:
            conexion.rollback()
            return jsonify({'error': f"Stock insuficiente. Disponibles: {producto['stock']}"}), 409
        cursor.execute('''INSERT INTO ventas
                          (id_usuario, id_producto, cantidad, precio_unitario)
                          VALUES (%s,%s,%s,%s)''',
                       (session['usuario_id'], producto_id, cantidad, producto['precio']))
        venta_id = cursor.lastrowid
        cursor.execute('UPDATE productos SET stock=stock-%s WHERE id_producto=%s', (cantidad, producto_id))
        cursor.execute('''INSERT INTO movimientos_inventario
                          (id_producto, producto_nombre, id_usuario, usuario_nombre, tipo,
                           unidades, stock_anterior, stock_nuevo, id_venta, motivo)
                          VALUES (%s,%s,%s,%s,'VENTA',%s,%s,%s,%s,'Salida por venta')''',
                       (producto_id, producto['nombre'], session['usuario_id'], session['usuario'],
                        -cantidad, producto['stock'], producto['stock'] - cantidad, venta_id))
        conexion.commit()
        return jsonify({'mensaje': 'Venta registrada correctamente', 'id_venta': venta_id,
                        'producto': producto['nombre'], 'cantidad': cantidad,
                        'total': float(producto['precio'] * cantidad),
                        'stock_restante': producto['stock'] - cantidad}), 201
    except Exception:
        conexion.rollback()
        app.logger.exception('No se pudo procesar la operación de ventas')
        return jsonify({'error': 'No se pudo completar la operación'}), 500
    finally:
        cursor.close()
        conexion.close()


@app.get('/api/reportes/ventas')
@login_requerido
def api_reporte_ventas_filtrado():
    if not tiene_rol('Administrador', 'Supervisor'):
        return acceso_denegado(api=True)
    condiciones, valores, error = filtros_ventas(request.args)
    if error:
        return jsonify({'error': error}), 400
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        return jsonify(consulta_ventas(cursor, condiciones, valores, limite=10000))
    finally:
        cursor.close()
        conexion.close()


@app.get('/reportes/ventas.csv')
@login_requerido
def reporte_ventas_csv():
    if not tiene_rol('Administrador', 'Supervisor'):
        return acceso_denegado()
    condiciones, valores, error = filtros_ventas(request.args)
    if error:
        return error, 400
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        registros = consulta_ventas(cursor, condiciones, valores, limite=10000)
        salida = io.StringIO()
        salida.write('\ufeff')
        escritor = csv.writer(salida)
        escritor.writerow(['Número de venta', 'Fecha', 'Vendedor', 'Producto', 'Unidades',
                           'Precio unitario', 'Total'])
        for registro in registros:
            campos = [registro['id_venta'],
                      registro['fecha'].strftime('%Y-%m-%d %H:%M:%S') if registro['fecha'] else '',
                      registro['usuario'], registro['producto'], registro['cantidad'],
                      registro['precio_unitario'], registro['total']]
            campos = [("'" + valor if isinstance(valor, str) and valor.startswith(('=', '+', '-', '@', '\t', '\r')) else valor)
                      for valor in campos]
            escritor.writerow(campos)
        return Response(salida.getvalue(), mimetype='text/csv; charset=utf-8',
                        headers={'Content-Disposition': 'attachment; filename=reporte_ventas.csv'})
    finally:
        cursor.close()
        conexion.close()


@app.get('/api/movimientos_inventario')
@login_requerido
def api_movimientos_inventario():
    if not tiene_rol('Administrador', 'Supervisor'):
        return acceso_denegado(api=True)
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        cursor.execute('''SELECT id_movimiento, fecha, tipo, producto_nombre, usuario_nombre,
                          unidades, stock_anterior, stock_nuevo, id_venta, motivo
                          FROM movimientos_inventario
                          ORDER BY fecha DESC, id_movimiento DESC LIMIT 200''')
        return jsonify(cursor.fetchall())
    finally:
        cursor.close()
        conexion.close()


@app.get('/reporte_productos')
@login_requerido
def reporte_productos():
    if not tiene_rol('Administrador', 'Supervisor'):
        return acceso_denegado()
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        cursor.execute('SELECT * FROM vista_productos_vendidos ORDER BY total_unidades DESC')
        return render_template('reporte_productos.html', productos=cursor.fetchall())
    finally:
        cursor.close()
        conexion.close()


@app.get('/dashboard_general')
@login_requerido
def dashboard_general():
    if not tiene_rol('Administrador', 'Supervisor'):
        return acceso_denegado()
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        cursor.execute('SELECT COUNT(*) AS total_usuarios FROM usuarios')
        usuarios = cursor.fetchone()
        cursor.execute('SELECT COUNT(*) AS total_productos FROM productos')
        productos = cursor.fetchone()
        cursor.execute('SELECT COUNT(*) AS total_ventas, COALESCE(SUM(cantidad),0) AS unidades FROM ventas')
        ventas_resumen = cursor.fetchone()
        return render_template('dashboard_general.html', usuarios=usuarios, productos=productos,
                               ventas={'total_ventas': ventas_resumen['total_ventas']},
                               unidades={'unidades': ventas_resumen['unidades']})
    finally:
        cursor.close()
        conexion.close()


@app.get('/api/dashboard')
@login_requerido
def api_dashboard():
    if not tiene_rol('Administrador', 'Supervisor'):
        return acceso_denegado(api=True)
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        cursor.execute('SELECT (SELECT COUNT(*) FROM usuarios) AS usuarios, (SELECT COUNT(*) FROM productos) AS productos, (SELECT COUNT(*) FROM ventas) AS ventas')
        return jsonify(cursor.fetchone())
    finally:
        cursor.close()
        conexion.close()


@app.get('/api/reporte_ventas')
@app.get('/api/ventas_usuario')
@login_requerido
def api_reporte_ventas():
    if not tiene_rol('Administrador', 'Supervisor', 'Empleado'):
        return acceso_denegado(api=True)
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        cursor.execute('SELECT * FROM vista_ventas_usuario ORDER BY total_ventas DESC')
        return jsonify(cursor.fetchall())
    finally:
        cursor.close()
        conexion.close()


@app.get('/api/stock')
@login_requerido
def api_stock():
    if not tiene_rol('Administrador', 'Supervisor'):
        return acceso_denegado(api=True)
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        cursor.execute('SELECT nombre, stock FROM productos ORDER BY nombre')
        return jsonify(cursor.fetchall())
    finally:
        cursor.close()
        conexion.close()


@app.get('/dashboard_ejecutivo')
@login_requerido
def dashboard_ejecutivo():
    if not tiene_rol('Administrador'):
        return acceso_denegado()
    return render_template('dashboard_ejecutivo.html')


@app.get('/api/dashboard_ejecutivo')
@login_requerido
def dashboard_ejecutivo_api():
    if not tiene_rol('Administrador'):
        return acceso_denegado(api=True)
    conexion = conectar_bd()
    cursor = conexion.cursor(dictionary=True)
    try:
        cursor.execute('SELECT COUNT(*) AS total FROM usuarios')
        total_usuarios = cursor.fetchone()['total']
        cursor.execute('SELECT COUNT(*) AS total FROM productos')
        total_productos = cursor.fetchone()['total']
        cursor.execute('SELECT nombre,total_unidades FROM vista_productos_vendidos ORDER BY total_unidades DESC LIMIT 1')
        producto_top = cursor.fetchone()
        cursor.execute('SELECT nombre,total_ventas FROM vista_ventas_usuario ORDER BY total_ventas DESC LIMIT 1')
        usuario_top = cursor.fetchone()
        cursor.execute('SELECT nombre,stock FROM vista_stock_bajo ORDER BY stock ASC LIMIT 1')
        stock_bajo = cursor.fetchone()
        return jsonify({'usuarios': total_usuarios, 'productos': total_productos,
                        'producto_top': producto_top, 'usuario_top': usuario_top,
                        'stock_bajo': stock_bajo})
    finally:
        cursor.close()
        conexion.close()


@app.get('/dashboard_graficas')
@login_requerido
def dashboard_graficas():
    if not tiene_rol('Administrador', 'Supervisor'):
        return acceso_denegado()
    return render_template('dashboard_graficas.html')


@app.get('/dashboard_ventas')
@login_requerido
def dashboard_ventas():
    if not tiene_rol('Administrador', 'Empleado'):
        return acceso_denegado()
    return redirect(url_for('ventas'))


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=os.getenv('FLASK_DEBUG') == '1')
