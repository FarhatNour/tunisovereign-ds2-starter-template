"""
Generates the UML class diagram DIRECTLY from the Django models, so the diagram can never drift
from the code (rubric 2.1 "exact correspondence with UML").

    cd backend && USE_SQLITE=1 python ../docs/uml/generate_class_diagram.py
Outputs docs/uml/class_diagram.dot / .png / .svg  (needs Graphviz `dot`).
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [ROOT, os.path.join(ROOT, "backend")]
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tunisovereign_config.settings")
os.environ.setdefault("USE_SQLITE", "1")

import django  # noqa: E402
django.setup()
from django.apps import apps  # noqa: E402
from django.db import models  # noqa: E402

COLORS = {"StakeholderUser": "#fde2e4", "CooperativeUnit": "#e2ece9", "ResourceNodePlot": "#e2ece9",
          "TelemetryReading": "#dfe7fd", "AnomalyAndForecastEvent": "#dfe7fd",
          "AgentLoopExecution": "#fff1c1", "OnChainZKReceipt": "#fff1c1"}


def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def type_name(f):
    t = f.get_internal_type().replace("Field", "")
    if isinstance(f, models.CharField):
        t += f"({f.max_length})"
    return t


def label(model):
    rows = [f'<TR><TD BGCOLOR="{COLORS.get(model.__name__, "#eee")}"><B>{model.__name__}</B></TD></TR>']
    attrs = []
    for f in model._meta.get_fields():
        if not getattr(f, "concrete", False) or f.auto_created and not f.concrete:
            continue
        if f.is_relation:
            continue
        flags = []
        if f.primary_key:
            flags.append("PK")
        if getattr(f, "unique", False) and not f.primary_key:
            flags.append("unique")
        if getattr(f, "db_index", False) and not f.primary_key:
            flags.append("idx")
        suffix = f"  «{', '.join(flags)}»" if flags else ""
        attrs.append(f"{esc(f.name)}: {esc(type_name(f))}{suffix}")
    for f in model._meta.get_fields():
        if f.is_relation and f.concrete:
            null = "?" if f.null else ""
            attrs.append(f"{esc(f.name)}_id: FK→{f.related_model.__name__}{null}")
    rows.append('<TR><TD ALIGN="LEFT" BALIGN="LEFT">' + "<BR/>".join(attrs) + "</TD></TR>")
    extra = []
    for c in model._meta.constraints:
        extra.append(f"constraint: {esc(c.name)}")
    for i in model._meta.indexes:
        extra.append(f"index: ({esc(', '.join(i.fields))})")
    for ch in [m for m in dir(model) if False]:
        pass
    if extra:
        rows.append('<TR><TD ALIGN="LEFT" BALIGN="LEFT"><FONT POINT-SIZE="9">' + "<BR/>".join(extra) + "</FONT></TD></TR>")
    return '<<TABLE BORDER="1" CELLBORDER="0" CELLSPACING="0" CELLPADDING="5">' + "".join(rows) + "</TABLE>>"


def main():
    ms = [m for m in apps.get_app_config("tunisovereign_core").get_models()]
    out = ['digraph G {', 'rankdir=LR; nodesep=0.5; ranksep=1.1; dpi=150;',
           'node [shape=plaintext, fontname="Helvetica", fontsize=11]; edge [fontname="Helvetica", fontsize=9];',
           'labelloc=t; label="TuniSovereign-AI - Domain Class Diagram (generated from Django models)";']
    for m in ms:
        out.append(f'{m.__name__} [label={label(m)}];')
    for m in ms:
        for f in m._meta.get_fields():
            if f.is_relation and f.concrete:
                one = isinstance(f, models.OneToOneField)
                card = "1 .. 1" if one else "*"
                out.append(f'{m.__name__} -> {f.related_model.__name__} [arrowhead=vee, '
                           f'headlabel="{ "1" }", taillabel="{"1" if one else "*"}", label="{f.name}"];')
    out.append("}")
    dot = os.path.join(HERE, "class_diagram.dot")
    open(dot, "w").write("\n".join(out))
    for fmt in ("png", "svg"):
        subprocess.run(["dot", f"-T{fmt}", dot, "-o", os.path.join(HERE, f"class_diagram.{fmt}")], check=True)
    print("class_diagram.png / .svg written")


if __name__ == "__main__":
    main()
