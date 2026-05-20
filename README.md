# MercAPP

Sistema POS (Punto de Venta) y Catálogo B2C premium para supermercados y tiendas minoristas.

## Características

* **Caja POS Interactiva:** Registro rápido de productos, lectura de códigos de barras y báscula.
* **Storefront B2C Integrado:** Catálogo web para clientes finales con pedidos a domicilio o recogida en tienda.
* **Sistema de Fiados (Deudas):** Control de saldos y cuentas de clientes con envío de facturas automatizadas por correo.
* **Diseño Personalizable:** Selección de colores, fuentes de Google Fonts y temas desde la pantalla de configuración del administrador.
* **Cajeros Múltiples:** Panel para gestionar cajeros con sesiones y control de ventas por turno.

## Instalación y Ejecución Local

1. Clonar el repositorio.
2. Crear un entorno virtual e instalar las dependencias:
   ```bash
   python -m venv venv
   source venv/bin/activate  # En Windows: venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. Configurar las variables en un archivo `.env` en la raíz del proyecto (ver `.env.example`).
4. Iniciar el servidor de desarrollo:
   ```bash
   python app.py
   ```

## Compilación del Ejecutable (Windows)

Para generar el ejecutable auto-migrable para el computador local:
```bash
pyinstaller mercapp.spec
```

## Licencia

Todos los derechos reservados.
