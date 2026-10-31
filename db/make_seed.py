# -*- coding: utf-8 -*-
"""Собирает out/seed_demo.sql из seed/seed_demo.sql.tpl.

  1. Подставляет настоящие Argon2id-хэши демо-паролей (нужен пакет argon2-cffi).
  2. Делает даты демо-данных «плавающими». В шаблоне они записаны относительно 22.10.2026; при установке функция
     pg_temp.sd() сдвигает каждую метку времени на число суток от этой даты до дня установки. Поэтому будущие
     мероприятия остаются будущими, а прошедшие — прошедшими, когда бы ни выполнялась установка (хоть на защите).
     Даты рождения (значения без времени) и значения вида now() ± интервал не сдвигаются.

Запуск: python make_seed.py
"""
import os
import re
from argon2 import PasswordHasher

HERE = os.path.dirname(os.path.abspath(__file__))
ANCHOR = "2026-10-22"       # день, относительно которого записаны даты шаблона
PASSWORDS = {"ARTUR": "Artur#2026", "SOFIA": "Sofia#2026", "ELENA": "Elena#2026", "MAXIM": "Maxim#2026",
             "ADMIN": "Admin#2026", "IGOR": "Igor#2026"}

SHIFT_FUNCTION = f"""
-- Даты ниже записаны относительно {ANCHOR[8:]}.{ANCHOR[5:7]}.{ANCHOR[:4]}; sd() сдвигает их на число суток до дня установки.
CREATE FUNCTION pg_temp.sd(p_ts timestamptz) RETURNS timestamptz LANGUAGE sql STABLE AS
$$ SELECT p_ts + (CURRENT_DATE - DATE '{ANCHOR}') * interval '1 day' $$;
"""

# литерал, состоящий только из метки времени с часовым поясом: '2026-11-14 19:00+03' или '2026-10-21 09:00:02+03'
TS_LITERAL = re.compile(r"(?<![\w\"'])'(\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?[+-]\d{2})'(?![\w'])")


def build():
    ph = PasswordHasher()
    with open(os.path.join(HERE, "seed", "seed_demo.sql.tpl"), encoding="utf-8") as f:
        s = f.read()
    for key, password in PASSWORDS.items():
        s = s.replace("{{HASH_%s}}" % key, ph.hash(password))
    s, n = TS_LITERAL.subn(r"pg_temp.sd('\1')", s)
    assert "BEGIN;\n" in s, "в шаблоне нет BEGIN;"
    s = s.replace("BEGIN;\n", "BEGIN;\n" + SHIFT_FUNCTION, 1)
    os.makedirs(os.path.join(HERE, "out"), exist_ok=True)
    with open(os.path.join(HERE, "out", "seed_demo.sql"), "w", encoding="utf-8", newline="\n") as f:
        f.write(s)
    print(f"seed ok: сдвигаемых меток времени {n}")


if __name__ == "__main__":
    build()
