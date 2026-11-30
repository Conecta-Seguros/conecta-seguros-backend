#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════╗
║       IMPORTADOR DE CLIENTES                                 ║
║                                                              ║
║  Lee el Excel, detecta columnas automáticamente,             ║
║  limpia y valida cada campo.                                 ║
║                                                              ║
║  Reglas de tolerancia:                                       ║
║  • Cédula inválida/vacía   → se salta el registro            ║
║  • Nombres vacíos          → se salta el registro            ║
║  • Celular inválido        → NULL en SQL                     ║
║  • Tel. oficina inválido   → NULL en SQL                     ║
║  • Email con espacios      → se limpian automáticamente      ║
║  • Email inválido          → NULL en SQL                     ║
║  • Estado cualquier valor  → siempre ACTIVO                  ║
║  • Beneficiarios/asegurados → ignorados                      ║
╚══════════════════════════════════════════════════════════════╝

Uso:
    python import_clients.py

Salida:
    clientes_insert_<archivo>.sql  → listo para revisar y ejecutar en PostgreSQL
"""

import pandas as pd
import unicodedata
import re
import sys
from datetime import datetime

# ================================================================
# CONFIGURACIÓN ─ ajusta según tu base de datos
# ================================================================
EXCEL_FILE = "DIRECTORIO_LA_GUAJIRA.xlsx"
OUTPUT_SQL = f"clientes_insert_{EXCEL_FILE}.sql"
SECCIONAL_ID = 14

# ================================================================
# CONSTANTES
# ================================================================
NOMBRES_TIPICOS = {
    "JORGE",
    "DANIEL",
    "MARIA",
    "JUAN",
    "ANA",
    "LUIS",
    "CARLOS",
    "PEDRO",
    "MIGUEL",
    "JOSE",
    "LAURA",
    "DIANA",
    "ANDRES",
    "ALEJANDRO",
    "SANDRA",
    "CLAUDIA",
    "MONICA",
    "PATRICIA",
    "ADRIANA",
    "CAMILO",
}

# ================================================================
# DETECCIÓN FLEXIBLE DE COLUMNAS
# ================================================================
COLUMNAS_KEYWORDS = {
    "APELLIDOS Y NOMBRES": [
        "apellidosynombresempleado",
        "apellidosynombres",
    ],
    "CEDULA EMPLEADO": [
        "cedulaempleado",
    ],
    "FECHA DE NACIMIENTO": [
        "fehcadenacimiento",
        "fechadenacimiento",
        "fechanac",
        "nacimiento",
    ],
    "DIRECCION RESIDENCIA": [
        "direccionresidencia",
        "direccion",
    ],
    "TEL. RES": [
        "tel.res",
        "telres",
    ],
    "DIR. OFICINA": [
        "dir.oficina",
        "diroficina",
    ],
    "TEL. OFICINA": [
        "tel.oficina",
        "teloficina",
    ],
    "E-MAIL": ["e-mail", "email", "correo", "mail"],
    "CELULAR": ["celular", "movil", "móvil", "cel."],
    "ESTADO": ["estado"],
}


def _normalizar(texto: str) -> str:
    texto = str(texto).strip().lower()
    texto = unicodedata.normalize("NFD", texto)
    texto = "".join(c for c in texto if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", "", texto)  # Remove all spaces


def detectar_columnas(df: pd.DataFrame) -> dict:
    columnas_reales = {_normalizar(c): c for c in df.columns}
    mapeo = {}
    no_encontradas = []

    for campo_logico, keywords in COLUMNAS_KEYWORDS.items():
        encontrado = None
        for col_norm, col_real in columnas_reales.items():
            for kw in keywords:
                kw_norm = kw.strip()
                if kw_norm in col_norm or kw_norm == col_norm:
                    encontrado = col_real
                    break
            if encontrado:
                break
        if encontrado:
            mapeo[campo_logico] = encontrado
        else:
            no_encontradas.append(campo_logico)

    print("📋 MAPEO DE COLUMNAS DETECTADO:")
    print(f"   Columnas encontradas en Excel: {list(df.columns)}")
    print(f"   Columnas normalizadas: {list(columnas_reales.keys())}")
    for campo, col_real in mapeo.items():
        print(f"   ✔  {campo:<35} → '{col_real}'")
    if no_encontradas:
        print()
        for campo in no_encontradas:
            print(
                f"   ⚠  No se encontró columna para: '{campo}' — se tratará como vacío"
            )
    print()
    return mapeo


def _col(mapeo: dict, campo: str, row) -> object:
    # Buscar con espacio al final también
    nombre_real = mapeo.get(campo)
    if nombre_real is None:
        nombre_real = mapeo.get(campo + " ")
    if nombre_real is None:
        nombre_real = mapeo.get(campo.strip() + " ")
    if nombre_real is None:
        return None
    return row.get(nombre_real)


# ================================================================
# FUNCIONES DE LIMPIEZA
# ================================================================


def _es_nulo(valor) -> bool:
    if valor is None:
        return True
    if isinstance(valor, float) and pd.isna(valor):
        return True
    try:
        if pd.isna(valor):
            return True
    except Exception:
        pass
    return str(valor).strip().lower() in ("nat", "nan", "none", "")


def limpiar_texto(valor) -> str | None:
    if _es_nulo(valor):
        return None
    limpio = str(valor).strip().upper()
    return limpio if limpio else None


def limpiar_cedula(valor) -> str | None:
    if _es_nulo(valor):
        return None
    texto = re.sub(r"\.0+$", "", str(valor).strip())
    if texto.lower() in ("nat", "nan", "none"):
        return None
    solo_digitos = re.sub(r"[\s.\-,]", "", texto)
    return solo_digitos if solo_digitos else None


def limpiar_celular(valor) -> str | None:
    if _es_nulo(valor):
        return None
    primero = re.split(r"[;,]", str(valor).strip())[0].strip()
    solo_digitos = re.sub(r"[^\d]", "", primero)
    if not solo_digitos:
        return None
    if re.match(r"^3\d{9}$", solo_digitos):
        return solo_digitos
    if len(solo_digitos) > 10:
        match = re.search(r"3\d{9}", solo_digitos)
        if match:
            return match.group()
    return None  # inválido → NULL


def limpiar_telefono(valor) -> str | None:
    if _es_nulo(valor):
        return None
    texto = re.sub(r"\b[Ee]xt\.?\s*\d+", "", str(valor).strip())
    texto = re.sub(r"#\d+", "", texto)
    solo_digitos = re.sub(r"[^\d]", "", texto)
    if not solo_digitos:
        return None
    return (
        solo_digitos if re.match(r"^\d{7,8}$", solo_digitos) else None
    )  # inválido → NULL


def limpiar_correo(valor) -> str | None:
    if _es_nulo(valor):
        return None
    primero = re.split(r"[;,]", str(valor).strip())[0].strip()
    sin_espacios = re.sub(r"\s+", "", primero).lower()
    if not sin_espacios:
        return None
    patron = r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$"
    return sin_espacios if re.match(patron, sin_espacios) else None  # inválido → NULL


def split_nombre(nombre_completo: str) -> tuple[str, str]:
    """Asume siempre formato APELLIDOS NOMBRES (apellidos primero)."""
    partes = nombre_completo.strip().split()
    if len(partes) == 0:
        return ("", "")
    if len(partes) == 1:
        return (partes[0], "")
    if len(partes) == 2:
        return (partes[0], partes[1])
    return (" ".join(partes[:2]), " ".join(partes[2:]))


# ================================================================
# HELPERS SQL
# ================================================================


def sql_str(valor) -> str:
    if valor is None or valor == "" or (isinstance(valor, float) and pd.isna(valor)):
        return "NULL"
    return f"'{str(valor).replace(chr(39), chr(39) * 2)}'"


def sql_date(valor) -> str:
    if _es_nulo(valor):
        return "NULL"
    try:
        return f"'{pd.Timestamp(valor).strftime('%Y-%m-%d')}'"
    except Exception:
        return "NULL"


# ================================================================
# PROGRAMA PRINCIPAL
# ================================================================


def main():
    SEP = "─" * 62

    print()
    print("╔══════════════════════════════════════════════════════════════╗")
    print(f"║       IMPORTADOR DE CLIENTES — {EXCEL_FILE:<30}║")
    print("╚══════════════════════════════════════════════════════════════╝")
    print()

    # Auto-detectar header row - explorar más filas
    print("   → Buscando header...")
    header_row = 2  # Default, pero intentaremos detectar mejor
    
    # Leer sin header para explorar
    df_raw = pd.read_excel(EXCEL_FILE, header=None, nrows=10)
    
    # Buscar la fila que contenga las columnas
    for h in range(10):
        if h >= len(df_raw):
            break
        row = df_raw.iloc[h]
        cols_str = [str(c).strip() for c in row.values if pd.notna(c)]
        # Buscar patrones como "APELLIDOS", "CEDULA", "NOMBRE", etc.
        has_name = any('apellido' in str(c).lower() for c in cols_str if pd.notna(c))
        has_cedula = any('cedula' in str(c).lower() for c in cols_str if pd.notna(c))
        has_nombre = any('nombre' in str(c).lower() and 'apellido' not in str(c).lower() for c in cols_str if pd.notna(c))
        
        if has_name or has_cedula or has_nombre:
            header_row = h
            print(f"   → Header encontrado en fila {h}: {cols_str[:5]}")
            break
    else:
        print(f"   → Usando header por defecto: {header_row}")
    
    df = pd.read_excel(EXCEL_FILE, header=header_row)
    
    # Limpiar nombres de columnas (quitar espacios)
    df.columns = [str(c).strip() for c in df.columns]

    print(f"✔ Archivo leído correctamente → {len(df)} registros")
    print(f"   Columnas encontradas: {list(df.columns)[:8]}...")
    print(SEP)
    print()

    col = detectar_columnas(df)
    print(SEP)

    advertencias = []
    omitidos = []
    registros_ok = []

    for idx, row in df.iterrows():
        fila = idx + 3

        # ── Limpiar ─────────────────────────────────────────────────
        nombre_raw = limpiar_texto(_col(col, "APELLIDOS Y NOMBRES", row))
        cedula = limpiar_cedula(_col(col, "CEDULA EMPLEADO", row))
        fecha_nac = _col(col, "FECHA DE NACIMIENTO", row)
        dir_res = limpiar_texto(_col(col, "DIRECCION RESIDENCIA", row))
        dir_ofi = limpiar_texto(_col(col, "DIR. OFICINA", row))
        tel_res = limpiar_telefono(_col(col, "TEL. RES", row))

        tel_ofi_val = _col(col, "TEL. OFICINA", row)
        tel_ofi_str = str(tel_ofi_val).strip() if not _es_nulo(tel_ofi_val) else ""
        tel_ofi = limpiar_telefono(tel_ofi_val)
        if not _es_nulo(tel_ofi_val) and tel_ofi is None:
            advertencias.append(
                f"  Fila {fila} [TEL. OFICINA]: '{tel_ofi_str}' inválido → NULL"
            )
        elif tel_ofi and "ext" in tel_ofi_str.lower():
            advertencias.append(
                f"  Fila {fila} [TEL. OFICINA]: extensión eliminada '{tel_ofi_str}' → '{tel_ofi}'"
            )

        correo_val = _col(col, "E-MAIL", row)
        correo_str = str(correo_val).strip() if not _es_nulo(correo_val) else ""
        correo = limpiar_correo(correo_val)
        if not _es_nulo(correo_val) and correo is None:
            advertencias.append(
                f"  Fila {fila} [E-MAIL]: '{correo_str}' inválido → NULL"
            )
        elif correo and " " in correo_str.split("@")[0]:
            advertencias.append(
                f"  Fila {fila} [E-MAIL]: espacios eliminados '{correo_str}' → '{correo}'"
            )
        elif correo and ";" in correo_str:
            advertencias.append(
                f"  Fila {fila} [E-MAIL]: múltiples correos → se usó '{correo}'"
            )

        celular_val = _col(col, "CELULAR", row)
        celular_str = str(celular_val).strip() if not _es_nulo(celular_val) else ""
        celular = limpiar_celular(celular_val)
        if not _es_nulo(celular_val) and celular is None:
            advertencias.append(
                f"  Fila {fila} [CELULAR]: '{celular_str}' inválido → NULL"
            )
        elif celular and celular not in celular_str:
            advertencias.append(
                f"  Fila {fila} [CELULAR]: extraído de '{celular_str}' → '{celular}'"
            )

        # ── Validación crítica: cédula y nombre ─────────────────────
        cedula_invalida = not cedula or not re.match(r"^\d{4,12}$", cedula)
        apellidos, nombres = split_nombre(nombre_raw) if nombre_raw else ("", "")
        sin_nombres = not apellidos.strip() or not nombres.strip()

        if cedula_invalida or sin_nombres:
            motivos = []
            if cedula_invalida:
                motivos.append(f"cédula inválida ('{cedula}')")
            if sin_nombres:
                motivos.append(f"nombre incompleto ('{nombre_raw}')")
            omitidos.append(f"  Fila {fila}: {' | '.join(motivos)}")
            continue

        registros_ok.append(
            {
                "fila": fila,
                "cedula": cedula,
                "apellidos": apellidos,
                "nombres": nombres,
                "fecha_nac": fecha_nac,
                "dir_res": dir_res,
                "tel_res": tel_res,
                "dir_ofi": dir_ofi,
                "tel_ofi": tel_ofi,
                "correo": correo,
                "celular": celular,
            }
        )

    # ── Resumen de omitidos ──────────────────────────────────────────
    if omitidos:
        print(f"⏭  REGISTROS OMITIDOS ({len(omitidos)}):")
        for o in omitidos:
            print(o)
        print(SEP)

    # ── Resumen de advertencias ──────────────────────────────────────
    if advertencias:
        print(f"\n⚠  AUTO-CORRECCIONES APLICADAS ({len(advertencias)}):")
        for a in advertencias:
            print(a)
        print(SEP)

    # ── Generar SQL ──────────────────────────────────────────────────
    print(f"\n✔ {len(registros_ok)} registros válidos — {len(omitidos)} omitidos")
    print(f"  Generando {OUTPUT_SQL}...\n")

    lineas = [
        "-- ============================================================",
        f"-- Importación: {EXCEL_FILE}",
        f"-- Generado:    {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"-- Registros:   {len(registros_ok)} clientes  |  {len(omitidos)} omitidos",
        "-- ============================================================",
        "-- IMPORTANTE: Revisa el archivo antes de ejecutarlo.",
        f"-- Verifica que SECCIONAL_ID = {SECCIONAL_ID} sea correcto.",
        "-- ============================================================",
        "",
        "BEGIN;",
        "",
    ]

    for r in registros_ok:
        lineas.append(
            f"-- [{r['fila']}] {r['apellidos']} {r['nombres']} | CC {r['cedula']}"
        )
        lineas += [
            "INSERT INTO clientes (",
            "    nombres, apellidos, cedula,",
            "    fecha_nacimiento, direccion_residencia,",
            "    telefono_residencia, direccion_oficina, telefono_oficina,",
            "    correo, celular, seccional_id, estado",
            ")",
            "VALUES (",
            f"    {sql_str(r['nombres'])}, {sql_str(r['apellidos'])}, {sql_str(r['cedula'])},",
            f"    {sql_date(r['fecha_nac'])}, {sql_str(r['dir_res'])},",
            f"    {sql_str(r['tel_res'])}, {sql_str(r['dir_ofi'])}, {sql_str(r['tel_ofi'])},",
            f"    {sql_str(r['correo'])}, {sql_str(r['celular'])}, {SECCIONAL_ID}, 'INACTIVO'",
            ") ON CONFLICT (cedula) DO NOTHING;",
            "",
        ]

    lineas += [
        "INSERT INTO asegurados (cliente_id, tipo_asegurado, fecha_creacion)",
        "SELECT id, 'CLIENTE', CURRENT_TIMESTAMP",
        "FROM clientes",
        "WHERE cedula IN ("
        + ", ".join(sql_str(r["cedula"]) for r in registros_ok)
        + ")",
        "ON CONFLICT DO NOTHING;",
        "",
        "COMMIT;",
        "",
        "-- ── Verificación post-inserción ────────────────────────────",
        "SELECT COUNT(*) AS clientes_insertados FROM clientes;",
    ]

    with open(OUTPUT_SQL, "w", encoding="utf-8") as f:
        f.write("\n".join(lineas))

    print(SEP)
    print(f"  ✔ {OUTPUT_SQL} generado exitosamente")
    print(f"  • {len(registros_ok)} clientes insertados")
    print(f"  • {len(omitidos)} registros omitidos (sin cédula o nombre)")
    print(SEP)
    print()
    print("  Pasos siguientes:")
    print(f"  1. Abre {OUTPUT_SQL} y verifica que los nombres estén bien divididos.")
    print(f"  2. Confirma que seccional_id = {SECCIONAL_ID} es correcto.")
    print("  3. Ejecuta en PostgreSQL:  \\i clientes_insert.sql")
    print()


if __name__ == "__main__":
    main()
