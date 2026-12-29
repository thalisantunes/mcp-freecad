"""Triângulos -> PNG, com z-buffer em numpy. Carregado pelo runner, dentro do freecadcmd.

Sem GUI não há renderizador garantido no FreeCAD (OpenGL offscreen depende do sistema) e o
mplot3d ordena mal faces que se cruzam. Aqui só entram numpy e stdlib.
"""

import contextlib
import os
import struct
import zlib

import numpy as np

BACKGROUND = (245, 246, 248)
EDGE_SHADE = 0.45
# Em pixels, a unidade de z depois da escala. Empate (faces coplanares) fica com o primeiro.
DEPTH_TOL = 0.01
THIN = 2.0  # altura em pixels abaixo da qual um triângulo também tem as arestas riscadas
# Cor de objeto não existe sem GUI: paleta fixa, repetida a partir do nono objeto.
PALETTE = (
    (92, 142, 204),
    (232, 146, 62),
    (96, 170, 100),
    (204, 90, 90),
    (148, 118, 190),
    (80, 176, 180),
    (200, 170, 70),
    (150, 150, 158),
)
# Vista -> (direita da imagem, para cima, para o observador), nos eixos do modelo.
_AXES = {
    "front": ((1, 0, 0), (0, 0, 1), (0, -1, 0)),
    "back": ((-1, 0, 0), (0, 0, 1), (0, 1, 0)),
    "top": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
    "bottom": ((1, 0, 0), (0, -1, 0), (0, 0, -1)),
    "right": ((0, 1, 0), (0, 0, 1), (1, 0, 0)),
    "left": ((0, -1, 0), (0, 0, 1), (-1, 0, 0)),
    "iso": ((1, 1, 0), (-1, 1, 2), (1, -1, 1)),
}
_LIGHT = (-0.3, 0.5, 0.8)  # no espaço da vista: do alto, à esquerda, atrás do observador


def _unit(v):
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def _rasterize(tris, width, height):
    """Índice do triângulo visível em cada pixel (-1 = fundo) e a profundidade dele.

    `tris` é (n, 3, xyz) em pixels.
    """
    depth = np.full((height, width), -np.inf, dtype=np.float32)
    index = np.full((height, width), -1, dtype=np.int32)
    for i, ((x0, y0, z0), (x1, y1, z1), (x2, y2, z2)) in enumerate(tris.tolist()):
        area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
        left, right = max(int(min(x0, x1, x2)), 0), min(int(max(x0, x1, x2)) + 1, width)
        top, bottom = max(int(min(y0, y1, y2)), 0), min(int(max(y0, y1, y2)) + 1, height)
        if abs(area) < 1e-9 or left >= right or top >= bottom:
            continue
        x = np.arange(left, right) + 0.5
        y = np.arange(top, bottom)[:, None] + 0.5
        # coordenadas baricêntricas do centro de cada pixel; a folga fecha a aresta comum
        a = ((x1 - x) * (y2 - y) - (x2 - x) * (y1 - y)) / area
        b = ((x2 - x) * (y0 - y) - (x0 - x) * (y2 - y)) / area
        c = 1.0 - a - b
        z = a * z0 + b * z1 + c * z2
        box = (slice(top, bottom), slice(left, right))
        hit = (a >= -1e-9) & (b >= -1e-9) & (c >= -1e-9) & (z > depth[box] + DEPTH_TOL)
        depth[box][hit] = z[hit]
        index[box][hit] = i
    return index, depth


def _trace_thin(tris, owner, index, depth):
    """Risca as arestas dos triângulos finos, que podem não cobrir o centro de pixel algum.

    Sem isso uma chapa ou um arame visto de perfil some. Para não engrossar o resto, o
    pixel não é riscado se o vizinho de través já é do mesmo objeto, à mesma distância ou
    mais perto.
    """
    edges = tris[:, [1, 2, 0]] - tris
    (ux, uy), (vx, vy) = edges[:, 0, :2].T, edges[:, 2, :2].T
    longest = np.hypot(edges[..., 0], edges[..., 1]).max(1)
    thin = np.flatnonzero(np.abs(ux * vy - uy * vx) <= THIN * longest)
    height, width = index.shape
    filled = np.where(index >= 0, owner[index], -1)
    filled_depth = depth.copy()
    for start in range(0, len(thin), 4096):  # em lotes, para limitar a memória
        ids = thin[start : start + 4096]
        begin, step = tris[ids].reshape(-1, 3), edges[ids].reshape(-1, 3)
        # Uma amostra por centro de pixel no eixo maior: a ponta do traço não passa da peça.
        steep = np.abs(step[:, 0]) < np.abs(step[:, 1])
        start_major = np.where(steep, begin[:, 1], begin[:, 0])
        span = np.where(steep, step[:, 1], step[:, 0])
        first = np.ceil(start_major + np.minimum(span, 0) - 0.5).astype(int)
        last = np.floor(start_major + np.maximum(span, 0) - 0.5).astype(int)
        count = np.maximum(last - first + 1, 0)
        edge = np.repeat(np.arange(len(count)), count)
        major = first[edge] + np.arange(len(edge)) - np.repeat(np.cumsum(count) - count, count)
        along = (major + 0.5 - start_major[edge]) / np.where(span == 0, 1, span)[edge]
        point = begin[edge] + step[edge] * along[:, None]
        x = np.clip(point[:, 0].astype(int), 0, width - 1)
        y = np.clip(point[:, 1].astype(int), 0, height - 1)
        z, tri, steep = point[:, 2], np.repeat(ids, 3)[edge], steep[edge]
        keep = z > depth[y, x] + DEPTH_TOL
        for side in (-1, 1):
            nx = np.clip(x + side * steep, 0, width - 1)
            ny = np.clip(y + side * ~steep, 0, height - 1)
            keep &= (filled[ny, nx] != owner[tri]) | (filled_depth[ny, nx] < z - 1)
        order = np.flatnonzero(keep)[np.argsort(z[keep])]  # o mais perto é escrito por último
        index[y[order], x[order]] = tri[order]
        depth[y[order], x[order]] = z[order]


def _write_png(path, image):
    height, width, _ = image.shape
    rows = np.zeros((height, width * 3 + 1), dtype=np.uint8)  # 1º byte da linha = filtro 0
    rows[:, 1:] = image.reshape(height, width * 3)

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    partial = f"{path}.{os.getpid()}.tmp"  # na mesma pasta, para o replace ser atômico
    try:
        with open(partial, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")
            f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)))
            f.write(chunk(b"IDAT", zlib.compress(rows.tobytes(), 6)))
            f.write(chunk(b"IEND", b""))
        os.replace(partial, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(partial)
        raise


def draw(parts, view, width, height, path):
    """Desenha `parts` em `path`. Cada item é um objeto: (vértices, triângulos, ids de face).

    Os ids de face separam as arestas que são contornadas: sem o contorno, o fundo de um
    rebaixo visto de cima tem o mesmo tom do topo e some.
    """
    vertices, triangles, faces, colors, owners = [], [], [], [], []
    offset = face_offset = 0
    for number, (verts, tris, ids) in enumerate(parts):
        vertices.append(np.asarray(verts, dtype=float))
        triangles.append(np.asarray(tris, dtype=int) + offset)
        faces.append(np.asarray(ids, dtype=int) + face_offset)
        colors.append(np.tile(PALETTE[number % len(PALETTE)], (len(tris), 1)))
        owners.append(np.full(len(tris), number, dtype=np.int32))
        offset += len(verts)
        face_offset += max(ids) + 1
    basis = _unit(np.array(_AXES[view], dtype=float))
    points = np.concatenate(vertices) @ basis.T  # x à direita, y para cima, z ao observador
    triangles = np.concatenate(triangles)

    scale_up = 2 if width * height <= 2048 * 2048 else 1  # antialiasing, se couber na memória
    w, h = width * scale_up, height * scale_up
    low, high = points[triangles].min((0, 1)), points[triangles].max((0, 1))
    size = np.maximum(high - low, 1e-9)
    margin = 0.04 * min(w, h)
    scale = min((w - 2 * margin) / size[0], (h - 2 * margin) / size[1])
    center = (low + high) / 2
    screen = (points - center) * scale * (1, -1, 1) + (w / 2, h / 2, 0)

    corners = points[triangles]
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normals = _unit(np.where(normals == 0, 1e-12, normals))
    normals[normals[:, 2] < 0] *= -1  # iluminação dos dois lados: malha nem sempre é orientada
    shade = 0.35 + 0.65 * np.clip(normals @ _unit(np.array(_LIGHT)), 0, 1)
    tri_color = np.concatenate(colors) * shade[:, None]

    index, depth = _rasterize(screen[triangles], w, h)
    _trace_thin(screen[triangles], np.concatenate(owners), index, depth)
    # índice -1 (fundo) cai na última linha/posição das tabelas
    image = np.vstack([tri_color, BACKGROUND]).astype(np.float32)[index]
    face = np.append(np.concatenate(faces), -1)[index]
    edge = np.zeros(face.shape, dtype=bool)
    for axis in (0, 1):
        differs = np.diff(face, axis=axis) != 0
        pad = [(0, 0), (0, 0)]
        for side in ((0, 1), (1, 0)):
            pad[axis] = side
            edge |= np.pad(differs, pad)
    image[edge & (index >= 0)] *= EDGE_SHADE
    if scale_up > 1:
        image = image.reshape(height, scale_up, width, scale_up, 3).mean((1, 3))
    _write_png(path, np.rint(image).astype(np.uint8))
