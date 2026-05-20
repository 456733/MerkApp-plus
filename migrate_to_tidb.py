import os
import sys
import ssl
from sqlalchemy import create_engine, MetaData, Table, select, text

def migrate_database(mysql_url):
    # Determine the local SQLite path
    sqlite_db_path = os.path.join(os.getenv('APPDATA'), 'MercAPP', 'mercapp.db')
    if not os.path.exists(sqlite_db_path):
        print(f"Error: No se encontró la base de datos local SQLite en: {sqlite_db_path}")
        print("Por favor ejecuta la aplicación localmente primero para asegurar que la base de datos existe.")
        sys.exit(1)
        
    print(f"Base de datos local encontrada: {sqlite_db_path}")
    print("Conectando a SQLite y reflejando esquema...")
    
    sqlite_engine = create_engine(f"sqlite:///{sqlite_db_path}")
    sqlite_meta = MetaData()
    try:
        sqlite_meta.reflect(bind=sqlite_engine)
    except Exception as e:
        print(f"Error al leer la base de datos SQLite: {e}")
        sys.exit(1)
        
    print(f"Tablas detectadas en SQLite: {list(sqlite_meta.tables.keys())}")
    
    # Configure SSL for TiDB Cloud connection (works on Windows/Linux)
    mysql_connect_args = {'connect_timeout': 30}
    if "mysql" in mysql_url:
        ssl_context = ssl.create_default_context()
        # On Windows, PyMySQL needs ssl=ssl_context to trust the standard CA root certs
        mysql_connect_args['ssl'] = ssl_context
        
    print("Conectando a TiDB Cloud...")
    try:
        mysql_engine = create_engine(mysql_url, connect_args=mysql_connect_args)
        # Verify connection
        with mysql_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        print("¡Conexión a TiDB Cloud exitosa!")
    except Exception as e:
        print(f"Error al conectar a TiDB Cloud: {e}")
        print("Verifica que el URL sea correcto y que tu dirección IP esté permitida en el Firewall de TiDB Cloud.")
        sys.exit(1)
        
    # Create all tables on MySQL first (if they don't exist)
    print("Creando tablas en TiDB Cloud si no existen...")
    try:
        sqlite_meta.create_all(bind=mysql_engine)
    except Exception as e:
        print(f"Error al crear tablas en TiDB Cloud: {e}")
        sys.exit(1)
        
    # Open connections
    sqlite_conn = sqlite_engine.connect()
    
    # Disable foreign key checks to prevent insertion order errors
    print("Desactivando restricciones de clave foránea en TiDB Cloud...")
    with mysql_engine.begin() as mysql_conn:
        mysql_conn.execute(text("SET FOREIGN_KEY_CHECKS = 0;"))
        
        # Migrate tables
        for table_name in sqlite_meta.tables:
            print(f"Migrando tabla '{table_name}'...")
            table = Table(table_name, sqlite_meta, autoload_with=sqlite_engine)
            
            # Read from SQLite
            rows = sqlite_conn.execute(select(table)).fetchall()
            if not rows:
                print(f"  -> Tabla '{table_name}' está vacía. Saltando.")
                continue
                
            # Prepare records
            data = [dict(row._mapping) for row in rows]
            
            # Delete old data in the target table to avoid duplicates if re-running
            mysql_conn.execute(table.delete())
            
            # Bulk insert into MySQL
            mysql_conn.execute(table.insert(), data)
            print(f"  -> ¡{len(data)} registros migrados con éxito!")
            
        mysql_conn.execute(text("SET FOREIGN_KEY_CHECKS = 1;"))
        
    sqlite_conn.close()
    print("\n=======================================================")
    print("¡MIGRACIÓN COMPLETADA CON ÉXITO!")
    print("Todos los datos, incluyendo cuentas de usuario y configuraciones,")
    print("fueron copiados a tu base de datos en TiDB Cloud.")
    print("=======================================================")

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Uso del script:")
        print("  python migrate_to_tidb.py \"mysql+pymysql://<usuario>:<contraseña>@<host>:<puerto>/<base_de_datos>\"")
        sys.exit(1)
        
    mysql_url = sys.argv[1]
    migrate_database(mysql_url)
