"""Synthetic source fixtures shared by the pure and database tests.

No real timetable row, instructor name or announcement line is reproduced here.
The layout mirrors the real export so the parser is exercised realistically;
the academic titles are real curriculum names, but every date, room and person
is invented.
"""

from __future__ import annotations

import csv
import io

COLUMNS = 25


def row(**cells: str) -> list[str]:
    data = [""] * COLUMNS
    for key, value in cells.items():
        data[int(key.removeprefix("c"))] = value
    return data


HEADER = row(
    c2="علوم الحاسب (100)",
    c7="نظم المعلومات (4)",
    c10="ذكاء اصطناعي (116)",
    c17="هندسة البرمجيات (160)",
)


def build_schedule_rows() -> list[list[str]]:
    return [
        row(c2="جامعة الاختبار - كلية الاختبار"),
        row(c2="جدول العام الدراسي 2026-2027م - الفصل الدراسي الاول - المستوى الرابع"),
        row(),
        list(HEADER),
        row(
            c0="اليوم",
            c1="ميعاد",
            c2="1",
            c3="2",
            c4="3",
            c5="4",
            c6="5",
            c7="1",
            c8="اليوم",
            c9="ميعاد",
            c10="1",
            c11="2",
            c12="3",
            c13="4",
            c14="5",
            c15="اليوم",
            c16="ميعاد",
            c17="1",
            c18="2",
            c19="3",
            c20="4",
            c21="5",
            c22="6",
            c23="7",
            c24="8",
        ),
        row(
            c0="السبت",
            c1="09 - 10",
            c2="مادة أ\nم/ معلم أ\nقاعة C1",
            c3="",
            c4="مادة ب\nم/ معلم ب\nمعمل C2",
            c7="مادة ج\nم/ معلم ج\nقاعة C3",
            c8="السبت",
            c9="09 - 10",
            c10="مادة د - معمل C4\nم/ معلم د",
            c15="السبت",
            c16="09 - 10",
            c17="مادة ه - قاعة C5\nم/ معلم ه",
        ),
        row(
            c0="",
            c1="10 - 11",
            c2="مادة و\nم/ معلم و\nمعمل C6",
            c9="10 - 11",
            c10="",
            c15="",
            c16="10 - 11",
            c17="الحضور في مبنى الكلية",
        ),
        row(c0="الأحد", c1="08 - 09", c2="", c10="مادة ز\nم/ معلم ز\nقاعة C7"),
    ]


def schedule_csv_bytes() -> bytes:
    buffer = io.StringIO()
    csv.writer(buffer).writerows(build_schedule_rows())
    return buffer.getvalue().encode("utf-8")


ANNOUNCEMENT = """\
بخصوص جدول الفاينل، دكتور المادة غير معاد مادتين وبقيت

تعلم الآلة المتقدم يوم 10/1
الروبوتات المعرفية يوم 21/1
التعديلات دي الشؤون بلغتني بيها ودول مش هينفع يتغيرو

وبنسبة كبيرة الجدول المبدئي كده:
29/12 انيميشن
5/1 فيجن
17/1 معالجة اللغات الطبيعية

مشروع الرؤية بالحاسب يوم الخميس 17/12
مشروع معالجة اللغات الطبيعية يوم الخميس 17/12
مشروع تعلم الآلة المتقدم يوم 19 أو 20
مشروع الحركة بالحاسب هيكون آخر يوم عملي الأسبوع الجاي
مشروع الروبوتات المعرفية ليه مناقشتين، واحدة أيام العملي والتانية بعد الفاينل
"""
