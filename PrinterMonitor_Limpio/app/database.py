
from pathlib import Path
import sqlite3

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_FILE = DATA_DIR / "printer_monitor.db"

DATA_DIR.mkdir(parents=True, exist_ok=True)


def get_connection():
    connection = sqlite3.connect(DB_FILE)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db():
    with get_connection() as connection:

        # INVENTARIO EXISTENTE
        connection.execute("""
            CREATE TABLE IF NOT EXISTS printers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre TEXT NOT NULL,
                ip TEXT NOT NULL UNIQUE,
                marca TEXT NOT NULL,
                modelo TEXT NOT NULL,
                sede TEXT NOT NULL,
                ubicacion TEXT NOT NULL,
                estado TEXT NOT NULL DEFAULT 'PENDIENTE',
                fecha_registro TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                numero_serie TEXT,
                mac TEXT,
                ultima_comprobacion TEXT
            )
        """)

        columnas = {
            fila["name"]
            for fila in connection.execute(
                "PRAGMA table_info(printers)"
            ).fetchall()
        }

        if "numero_serie" not in columnas:
            connection.execute("""
                ALTER TABLE printers
                ADD COLUMN numero_serie TEXT
            """)

        if "mac" not in columnas:
            connection.execute("""
                ALTER TABLE printers
                ADD COLUMN mac TEXT
            """)

        if "ultima_comprobacion" not in columnas:
            connection.execute("""
                ALTER TABLE printers
                ADD COLUMN ultima_comprobacion TEXT
            """)

        # 1. EJECUCIONES DE DESCUBRIMIENTO
        connection.execute("""
            CREATE TABLE IF NOT EXISTS printer_discovery_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                printer_id INTEGER NOT NULL,
                started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                completed_at TEXT,
                status TEXT NOT NULL DEFAULT 'PENDIENTE',
                methods_json TEXT,
                objects_found INTEGER DEFAULT 0,
                error_summary TEXT,
                FOREIGN KEY (printer_id)
                    REFERENCES printers(id)
                    ON DELETE CASCADE
            )
        """)

        # 2. CAPACIDADES DETECTADAS
        connection.execute("""
            CREATE TABLE IF NOT EXISTS printer_capabilities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                printer_id INTEGER NOT NULL,
                capability_key TEXT NOT NULL,
                display_name TEXT,
                support_status TEXT NOT NULL DEFAULT 'NO_VERIFICADO',
                evidence_type TEXT,
                source TEXT NOT NULL DEFAULT 'SNMP',
                source_oid TEXT,
                details_json TEXT,
                last_seen TEXT,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (printer_id)
                    REFERENCES printers(id)
                    ON DELETE CASCADE,
                UNIQUE (printer_id, capability_key, source)
            )
        """)

        # 3. ÚLTIMOS CONTADORES Y MÉTRICAS
        connection.execute("""
            CREATE TABLE IF NOT EXISTS printer_metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                printer_id INTEGER NOT NULL,
                metric_key TEXT NOT NULL,
                display_name TEXT,
                category TEXT,
                value_numeric REAL,
                value_text TEXT,
                unit TEXT,
                source TEXT NOT NULL DEFAULT 'SNMP',
                source_oid TEXT,
                quality TEXT DEFAULT 'OBSERVADO',
                observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (printer_id)
                    REFERENCES printers(id)
                    ON DELETE CASCADE,
                UNIQUE (printer_id, metric_key, source)
            )
        """)

        # 4. HISTORIAL DE MÉTRICAS
        connection.execute("""
            CREATE TABLE IF NOT EXISTS printer_metrics_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                printer_id INTEGER NOT NULL,
                metric_key TEXT NOT NULL,
                display_name TEXT,
                category TEXT,
                value_numeric REAL,
                value_text TEXT,
                unit TEXT,
                source TEXT NOT NULL DEFAULT 'SNMP',
                source_oid TEXT,
                quality TEXT DEFAULT 'OBSERVADO',
                recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (printer_id)
                    REFERENCES printers(id)
                    ON DELETE CASCADE
            )
        """)

        # 5. HARDWARE Y COMPONENTES
        connection.execute("""
            CREATE TABLE IF NOT EXISTS printer_hardware (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                printer_id INTEGER NOT NULL,
                component_key TEXT NOT NULL,
                component_type TEXT,
                name TEXT,
                status TEXT,
                source TEXT NOT NULL DEFAULT 'SNMP',
                source_oid TEXT,
                details_json TEXT,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (printer_id)
                    REFERENCES printers(id)
                    ON DELETE CASCADE,
                UNIQUE (printer_id, component_key, source)
            )
        """)

        # 6. ESTADO ACTUAL DE CONSUMIBLES
        connection.execute("""
            CREATE TABLE IF NOT EXISTS printer_supplies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                printer_id INTEGER NOT NULL,
                device_index INTEGER NOT NULL,
                supply_index INTEGER NOT NULL,
                name TEXT,
                class_code INTEGER,
                type_code INTEGER,
                unit_code INTEGER,
                level REAL,
                max_capacity REAL,
                percentage REAL,
                source TEXT NOT NULL DEFAULT 'Printer-MIB',
                source_oid TEXT,
                observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (printer_id)
                    REFERENCES printers(id)
                    ON DELETE CASCADE,
                UNIQUE (printer_id, device_index, supply_index)
            )
        """)

        # 7. HISTORIAL DE CONSUMIBLES
        connection.execute("""
            CREATE TABLE IF NOT EXISTS printer_supplies_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                printer_id INTEGER NOT NULL,
                device_index INTEGER NOT NULL,
                supply_index INTEGER NOT NULL,
                name TEXT,
                class_code INTEGER,
                type_code INTEGER,
                unit_code INTEGER,
                level REAL,
                max_capacity REAL,
                percentage REAL,
                source TEXT NOT NULL DEFAULT 'Printer-MIB',
                source_oid TEXT,
                recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (printer_id)
                    REFERENCES printers(id)
                    ON DELETE CASCADE
            )
        """)

        # 8. ALERTAS Y EVENTOS
        connection.execute("""
            CREATE TABLE IF NOT EXISTS printer_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                printer_id INTEGER NOT NULL,
                alert_key TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'INFORMATIVA',
                status TEXT NOT NULL DEFAULT 'ACTIVA',
                message TEXT NOT NULL,
                source TEXT,
                details_json TEXT,
                first_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                last_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                resolved_at TEXT,
                FOREIGN KEY (printer_id)
                    REFERENCES printers(id)
                    ON DELETE CASCADE
            )
        """)

        # 9. OBJETOS SNMP DESCUBIERTOS
        connection.execute("""
            CREATE TABLE IF NOT EXISTS printer_discovery_objects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                printer_id INTEGER NOT NULL,
                discovery_run_id INTEGER NOT NULL,
                oid TEXT NOT NULL,
                value_text TEXT,
                value_type TEXT,
                mib_module TEXT,
                source TEXT NOT NULL DEFAULT 'SNMP',
                observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

                FOREIGN KEY (printer_id)
                    REFERENCES printers(id)
                    ON DELETE CASCADE,

                FOREIGN KEY (discovery_run_id)
                    REFERENCES printer_discovery_runs(id)
                    ON DELETE CASCADE,

                UNIQUE (discovery_run_id, oid)
            )
        """)

        # ÍNDICES
        indices = [
            """
            CREATE INDEX IF NOT EXISTS idx_discovery_printer
            ON printer_discovery_runs(printer_id, started_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_capabilities_printer
            ON printer_capabilities(printer_id, capability_key)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_metrics_printer
            ON printer_metrics(printer_id, category)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_metrics_history_date
            ON printer_metrics_history(printer_id, metric_key, recorded_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_hardware_printer
            ON printer_hardware(printer_id, component_type)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_supplies_printer
            ON printer_supplies(printer_id)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_supplies_history_date
            ON printer_supplies_history(printer_id, recorded_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_alerts_printer
            ON printer_alerts(printer_id, status, severity)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_discovery_objects_printer
            ON printer_discovery_objects(printer_id, observed_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_discovery_objects_run
            ON printer_discovery_objects(discovery_run_id)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_discovery_objects_oid
            ON printer_discovery_objects(oid)
            """,
        ]

        for sentencia in indices:
            connection.execute(sentencia)


if __name__ == "__main__":
    init_db()
    print("Base de datos inicializada correctamente.")
    print(f"Ubicacion: {DB_FILE}")
