"""doc_render com o freecadcmd de verdade: o PNG é decodificado aqui, sem dependência nova."""

import shlex
import struct
import time
import zlib
from pathlib import Path

import pytest

from mcp_freecad import server
from mcp_freecad.errors import FreecadNotFound
from mcp_freecad.freecad_cmd import resolve_cmd


def _freecad_available() -> bool:
    try:
        resolve_cmd()
    except FreecadNotFound:
        return False
    return True


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _freecad_available(), reason="FreeCAD (freecadcmd) não encontrado"),
]


def read_png(path):
    """Linhas de pixels (r, g, b) de um PNG RGB de 8 bits sem filtro, o que o render grava."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat = 8, b""
    while pos < len(data):
        size, kind = struct.unpack(">I4s", data[pos : pos + 8])
        chunk = data[pos + 8 : pos + 8 + size]
        if kind == b"IHDR":
            width, height, depth, color = struct.unpack(">IIBB", chunk[:10])
            assert (depth, color) == (8, 2)
        elif kind == b"IDAT":
            idat += chunk
        pos += size + 12
    raw, stride = zlib.decompress(idat), width * 3 + 1
    assert len(raw) == stride * height and set(raw[::stride]) == {0}
    return [
        [tuple(raw[y * stride + 1 + x * 3 : y * stride + 4 + x * 3]) for x in range(width)]
        for y in range(height)
    ]


def drawn(pixels):
    """(x, y, cor) dos pixels que não são o fundo (a cor do canto)."""
    background = pixels[0][0]
    return [(x, y, p) for y, row in enumerate(pixels) for x, p in enumerate(row) if p != background]


def hues(pixels):
    """Quantos pixels por canal dominante: separa as peças pela cor, apesar do sombreamento."""
    count = [0, 0, 0]
    for _, _, p in drawn(pixels):
        if max(p) - min(p) > 30:
            count[p.index(max(p))] += 1
    return count


def render(model, out, **kwargs):
    result = server.doc_render(str(model), str(out), **kwargs)
    assert "error" not in result, result
    assert result["out_path"] == str(out) and result["bytes"] == out.stat().st_size
    return read_png(out)


@pytest.fixture(scope="module")
def models(tmp_path_factory):
    """Um lote só: cubo (em vários formatos), rebaixo, montagem aninhada e os casos difíceis."""
    out = tmp_path_factory.mktemp("render")
    result = server.part_run_script(
        """
V, P, R = FreeCAD.Vector, FreeCAD.Placement, FreeCAD.Rotation
Part.makeBox(10, 10, 10).exportStep(OUT_DIR + "/cubo.step")
Part.makeBox(10, 10, 10).exportStl(OUT_DIR + "/cubo.stl")
Part.makeBox(40, 30, 10).cut(Part.makeBox(10, 10, 5, V(5, 5, 5))).exportStep(
    OUT_DIR + "/rebaixo.step")
# As duas caixas têm Placement local nulo: só o do App::Part as separa.
mont = FreeCAD.newDocument("montagem")
conjunto = mont.addObject("App::Part", "Conjunto")
for nome, x in (("A", 0), ("B", 30)):
    sub = mont.addObject("App::Part", "Sub" + nome)
    sub.Placement = P(V(x, 0, 0), R())
    conjunto.addObject(sub)
    caixa = mont.addObject("Part::Box", nome)
    sub.addObject(caixa)
mont.recompute()
mont.saveAs(OUT_DIR + "/montagem.FCStd")
import Mesh, MeshPart
malha = MeshPart.meshFromShape(
    Shape=Part.makeBox(10, 10, 10), LinearDeflection=0.1, AngularDeflection=0.5, Relative=False
)
for ext in ("obj", "ply", "3mf"):
    malha.write(OUT_DIR + "/cubo." + ext)
Part.makeTorus(1, 0.3).exportBrep(OUT_DIR + "/toro.brep")
chapa = Part.makeBox(100, 100, 2)
furos = [Part.makeCylinder(1.5, 2, V(i * 5 + 2.5, j * 5 + 2.5, 0))
         for i in range(20) for j in range(20)]
chapa.cut(Part.makeCompound(furos)).exportBrep(OUT_DIR + "/furos.brep")
Part.makeBox(300, 200, 0.1).exportStep(OUT_DIR + "/fina.step")
# Diâmetro de 0,1 mm em 300 mm: menos de meio pixel em 1200 px de largura.
arames = [Part.makeCylinder(0.05, 300, V(0, 0, i * 10.37), V(1, 0, 0)) for i in range(9)]
Part.makeCompound(arames).exportBrep(OUT_DIR + "/arames.brep")
tampado = FreeCAD.newDocument("tampado")
tampado.addObject("Part::Feature", "Caixa").Shape = Part.makeBox(300, 1, 90, V(0, -5, -1))
tampado.addObject("Part::Feature", "Arames").Shape = Part.makeCompound(arames)
tampado.saveAs(OUT_DIR + "/tampado.FCStd")
cruz = FreeCAD.newDocument("cruz")
cruz.addObject("Part::Feature", "X").Shape = Part.makeBox(40, 6, 6, V(-20, -3, 0))
cruz.addObject("Part::Feature", "Y").Shape = Part.makeBox(6, 40, 6, V(-3, -20, 0))
cruz.saveAs(OUT_DIR + "/cruz.FCStd")
vazio = FreeCAD.newDocument("vazio")
linha = vazio.addObject("Part::Line", "Linha")
vazio.recompute()
vazio.saveAs(OUT_DIR + "/linha.FCStd")
""",
        str(out),
    )
    assert "error" not in result, result
    return out


@pytest.mark.parametrize("name", ["cubo.step", "cubo.stl", "cubo.obj", "cubo.ply", "cubo.3mf"])
def test_cube_is_drawn_centered_with_a_small_margin(models, tmp_path, name):
    pixels = render(models / name, tmp_path / "c.png", width=320, height=240)
    assert (len(pixels[0]), len(pixels)) == (320, 240)
    border = pixels[0] + pixels[-1] + [r[0] for r in pixels] + [r[-1] for r in pixels]
    assert len(set(border)) == 1 and min(border[0]) > 220, "fundo claro nas quatro bordas"
    xs, ys = [x for x, _, _ in drawn(pixels)], [y for _, y, _ in drawn(pixels)]
    assert min(ys) < 24 and max(ys) > 215, "o cubo não preenche a altura"
    assert abs((min(xs) + max(xs)) / 2 - 160) <= 2
    # hexágono do cubo em isométrica: largura/altura = raiz(3)/2
    assert (max(xs) - min(xs)) / (max(ys) - min(ys)) == pytest.approx(0.866, abs=0.02)
    assert len({p for _, _, p in drawn(pixels)}) >= 3, "as três faces têm tons diferentes"


@pytest.mark.parametrize("view", ["front", "back", "top", "bottom", "left", "right"])
def test_every_view_of_a_cube_is_a_square(models, tmp_path, view):
    pixels = render(models / "cubo.step", tmp_path / "c.png", view=view, width=200, height=200)
    xs, ys = [x for x, _, _ in drawn(pixels)], [y for _, y, _ in drawn(pixels)]
    assert max(xs) - min(xs) == pytest.approx(max(ys) - min(ys), abs=1)
    assert max(xs) - min(xs) > 170


def test_pocket_outline_is_visible_from_the_top(models, tmp_path):
    # O fundo do rebaixo tem o mesmo tom do topo: só o contorno o separa.
    pixels = render(models / "rebaixo.step", tmp_path / "r.png", view="top", width=400, height=300)
    row = pixels[len(pixels) * 2 // 3]  # y = 10 do modelo, dentro do rebaixo (5 a 15)
    body = [sum(p) for p in row]
    inner = body[40:360]
    assert len([v for v in inner if v < inner[len(inner) // 2] - 60]) >= 2


def test_nearer_part_hides_the_farther_one(models, tmp_path):
    # Vista da direita: B (x=30) fica na frente de A e cobre tudo dela.
    right = render(models / "montagem.FCStd", tmp_path / "d.png", view="right")
    left = render(models / "montagem.FCStd", tmp_path / "e.png", view="left")
    assert sorted(hues(right))[:2] == [0, 0] and sorted(hues(left))[:2] == [0, 0]
    assert hues(right).index(max(hues(right))) != hues(left).index(max(hues(left)))


def test_assembly_parts_are_apart_and_have_distinct_colors(models, tmp_path):
    pixels = render(models / "montagem.FCStd", tmp_path / "m.png", view="front")
    columns = sorted({x for x, _, _ in drawn(pixels)})
    gaps = [b - a for a, b in zip(columns, columns[1:], strict=False) if b - a > 1]
    assert len(gaps) == 1 and gaps[0] > 500, "Placement global: 10 + 20 de vão + 10"
    assert sum(1 for n in hues(pixels) if n > 1000) == 2


def test_wires_only_document_has_nothing_to_draw(models, tmp_path):
    result = server.doc_render(str(models / "linha.FCStd"), str(tmp_path / "l.png"))
    assert result["error"].startswith("[MF-OP-1] nada para desenhar")
    assert not (tmp_path / "l.png").exists()


@pytest.mark.parametrize("name", ["toro.brep", "furos.brep"])
def test_small_curves_and_many_holes_do_not_blow_the_time(models, tmp_path, name):
    start = time.monotonic()
    pixels = render(models / name, tmp_path / "t.png", width=400, height=300)
    assert time.monotonic() - start < 30
    assert len(drawn(pixels)) > 10_000


def rows_runs(pixels):
    """Quantas faixas horizontais separadas têm algo desenhado."""
    rows = sorted({y for _, y, _ in drawn(pixels)})
    return sum(1 for i, y in enumerate(rows) if i == 0 or y - rows[i - 1] > 1)


def test_thin_plate_seen_edge_on_is_still_there(models, tmp_path):
    pixels = render(models / "fina.step", tmp_path / "f.png", view="front")
    assert len({x for x, _, _ in drawn(pixels)}) > 1090, "a chapa sumiu ou saiu picotada"
    assert len({y for _, y, _ in drawn(pixels)}) <= 2, "a linha engrossou"


def test_every_thin_wire_shows_up(models, tmp_path):
    pixels = render(models / "arames.brep", tmp_path / "a.png", view="front")
    assert rows_runs(pixels) == 9


def test_thin_wires_behind_a_part_stay_hidden(models, tmp_path):
    pixels = render(models / "tampado.FCStd", tmp_path / "t.png", view="front")
    assert hues(pixels)[0] == 0 and hues(pixels)[2] > 10_000, "só a caixa, que é a azul"


def test_coplanar_overlap_is_won_by_the_first_object(models, tmp_path):
    pixels = render(models / "cruz.FCStd", tmp_path / "x.png", view="top", width=400, height=400)
    # o quadrado comum fica no centro, com cerca de 55 px de lado
    center = {p for row in pixels[180:221] for p in row[180:221]}
    assert len(center) == 1, "faces coplanares salpicadas"
    (color,) = center
    assert color.index(max(color)) == 2, "o primeiro objeto (azul) vence"


def test_above_2048_square_there_is_no_antialiasing(models, tmp_path):
    out = tmp_path / "g.png"
    pixels = render(models / "cubo.step", out, view="top", width=2049, height=2049)
    assert (len(pixels[0]), len(pixels)) == (2049, 2049)
    assert len({p for row in pixels for p in row}) == 3, "fundo, face e contorno, sem meio-tom"


def test_failed_write_keeps_the_previous_png(tmp_path):
    source = Path(server.__file__).with_name("render_png.py")
    out = tmp_path / "antes.png"
    out.write_bytes(b"anterior")
    result = server.part_run_script(
        f"""
import importlib.util, zlib
import numpy
spec = importlib.util.spec_from_file_location("r", {str(source)!r})
render_png = importlib.util.module_from_spec(spec)
spec.loader.exec_module(render_png)
def falha(*_):
    raise OSError("disco cheio")
zlib.compress = falha
try:
    render_png._write_png({str(out)!r}, numpy.zeros((2, 2, 3), dtype=numpy.uint8))
except OSError as exc:
    print(exc)
""",
        str(tmp_path),
    )
    assert "disco cheio" in result["stdout"], result
    assert out.read_bytes() == b"anterior"
    assert [p.name for p in tmp_path.iterdir()] == ["antes.png"], "sobrou temporário"


def test_missing_numpy_is_a_documented_error(models, tmp_path, monkeypatch):
    # O freecadcmd roda os scripts na ordem: este bloqueia o numpy antes do runner.
    block = tmp_path / "sem_numpy.py"
    block.write_text("import sys\nsys.modules['numpy'] = None\n")
    monkeypatch.setenv("MCP_FREECAD_CMD", shlex.join([*resolve_cmd(), str(block)]))
    result = server.doc_render(str(models / "cubo.step"), str(tmp_path / "n.png"))
    assert result == {"error": "[MF-OP-1] doc_render precisa do numpy no Python do FreeCAD"}


def test_medium_part_renders_quickly(tmp_path):
    result = server.part_run_script(
        "import MeshPart\n"
        "m = MeshPart.meshFromShape(Shape=Part.makeSphere(20), LinearDeflection=0.006,\n"
        "                           AngularDeflection=0.04, Relative=False)\n"
        "m.write(OUT_DIR + '/esfera.stl')\nprint(m.CountFacets)",
        str(tmp_path),
    )
    assert 40_000 < int(result["stdout"]) < 70_000, result["stdout"]
    start = time.monotonic()
    render(tmp_path / "esfera.stl", tmp_path / "esfera.png")
    assert time.monotonic() - start < 30
