#!/usr/bin/env python
# -*- coding: utf-8 -*-

with open('parser.py', 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Находим последнюю строку с "return page_data" в EstoreParser
# Это должно быть после строки 1950
target_idx = None
for i in range(1955, min(1965, len(lines))):
    if 'return page_data' in lines[i]:
        target_idx = i
        break

if target_idx:
    # Обрезаем до этой строки включительно
    new_lines = lines[:target_idx + 1]
    with open('parser.py', 'w', encoding='utf-8') as f:
        f.writelines(new_lines)
    print(f"✓ Файл обрезан до строки {target_idx + 1} (было {len(lines)} строк)")
    print(f"Последняя строка: {new_lines[-1].rstrip()[:60]}")
else:
    print(f"✗ Не найдена строка 'return page_data' после строки 1955")
    print(f"Всего строк в файле: {len(lines)}")
