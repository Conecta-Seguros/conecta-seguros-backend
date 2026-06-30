#!/usr/bin/env python3

with open("clientes_insert_DIRECTORIO_ANTIOQUIA.xlsx.sql", "r") as f:
    content = f.read()

lines = content.split("\n")

insert_starts = []
for i, line in enumerate(lines):
    if line.strip().startswith("INSERT INTO clientes"):
        insert_starts.append(i)

print(f"Found {len(insert_starts)} INSERT statements")

CHUNK_SIZE = 100
TOTAL = (len(insert_starts) // CHUNK_SIZE) + (
    1 if len(insert_starts) % CHUNK_SIZE else 0
)

for chunk_num in range(TOTAL):
    start_idx = chunk_num * CHUNK_SIZE
    end_idx = min(start_idx + CHUNK_SIZE, len(insert_starts))
    start_line = insert_starts[start_idx]
    if end_idx < len(insert_starts):
        end_line = insert_starts[end_idx]
    else:
        end_line = len(lines)

    insert_lines = lines[start_line:end_line]

    output = f"""-- ============================================================
-- Importación: DIRECTORIO_ANTIOQUIA.xlsx  
-- Chunk: {chunk_num + 1}/{TOTAL}
-- ============================================================

BEGIN;

"""
    output += "\n".join(insert_lines)
    output += "\n\nCOMMIT;"

    with open(f"clientes_chunk_{chunk_num + 1}.sql", "w") as f:
        f.write(output)

    print(f"Created chunk {chunk_num + 1} with {end_idx - start_idx} inserts")

print("Done!")
