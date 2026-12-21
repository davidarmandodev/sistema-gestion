USE sistema_gestion;


-- ============================================================
-- VISTA 1: VENTAS POR USUARIO
-- ============================================================

CREATE OR REPLACE VIEW vista_ventas_usuario AS
SELECT
    u.id_usuario,
    u.nombre,
    SUM(v.cantidad) AS total_ventas
FROM usuarios u
INNER JOIN ventas v
    ON u.id_usuario = v.id_usuario
GROUP BY
    u.id_usuario,
    u.nombre;


-- ============================================================
-- VISTA 2: PRODUCTOS VENDIDOS
-- ============================================================

CREATE OR REPLACE VIEW vista_productos_vendidos AS
SELECT
    p.id_producto,
    p.nombre,
    SUM(v.cantidad) AS total_unidades
FROM productos p
INNER JOIN ventas v
    ON p.id_producto = v.id_producto
GROUP BY
    p.id_producto,
    p.nombre;


-- ============================================================
-- VISTA 3: PRODUCTOS CON STOCK BAJO
-- ============================================================

CREATE OR REPLACE VIEW vista_stock_bajo AS
SELECT
    id_producto,
    nombre,
    stock
FROM productos
WHERE stock < 20;