USE sistema_gestion;

INSERT INTO usuarios
(nombre, correo, contrasena, rol)
VALUES
('Administrador', 'admin@sistemagestion.com', '1234', 'Administrador'),

('Supervisor', 'supervisor@sistemagestion.com', '1234', 'Supervisor'),

('Empleado', 'empleado@sistemagestion.com', '1234', 'Empleado');


INSERT INTO productos
(nombre, precio, stock)
VALUES
('Laptop Lenovo', 2850000, 15),

('Monitor LG 24 pulgadas', 780000, 40),

('Teclado inalámbrico Logitech', 180000, 8),

('Mouse inalámbrico Logitech', 95000, 25),

('Disco SSD Kingston 500GB', 320000, 30);

INSERT INTO ventas
(id_usuario, id_producto, cantidad, precio_unitario)
VALUES
(1, 1, 2, 2850000),
(1, 2, 3, 780000),
(2, 3, 1, 180000),
(3, 4, 5, 95000),
(2, 5, 2, 320000);
