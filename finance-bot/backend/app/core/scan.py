"""Подготовка фото чека: найти бумагу, выровнять наклон, убрать тени."""

import math
from itertools import pairwise
from statistics import pvariance

from PIL import Image, ImageChops, ImageFilter, ImageMath, ImageOps, ImageStat

WORK_WIDTH = 1500  # ширина кадра при выпрямлении
QUICK_WIDTH = 1300
TEXT_WIDTH = 1100  # ширина чека при чтении


def prepare_quick(image: Image.Image) -> Image.Image:
    """Простой случай: ровный чек на тёмном столе. Втрое быстрее подробного разбора."""
    image = _denoise(image)
    angle = _quick_skew(_crop_paper(image, 0.15))
    if abs(angle) >= 0.2:
        image = image.rotate(angle, Image.BICUBIC, expand=True, fillcolor=_table_tone(image))
    return _quick_size(_crop_text(_flatten(_crop_paper(image, 0.5))))


def zoom(clean: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
    """Второй проход: только та часть кадра, где уверенно прочитались слова."""
    pad = 25
    return _quick_size(clean.crop((max(0, box[0] - pad), max(0, box[1] - pad),
                                min(clean.width, box[2] + pad), min(clean.height, box[3] + pad))))


def _quick_size(flat: Image.Image) -> Image.Image:
    height = max(1, min(flat.height * QUICK_WIDTH // flat.width, 6000))
    flat = flat.resize((QUICK_WIDTH, height), Image.LANCZOS)
    return ImageOps.expand(ImageOps.autocontrast(flat, cutoff=(1, 40)), 30, 255)


def _table_tone(image: Image.Image) -> int:
    pixels = sorted(image.resize((40, 40), Image.BOX).tobytes())
    return pixels[len(pixels) // 10]


def _crop_paper(image: Image.Image, share: float) -> Image.Image:
    """Бумага светлее стола. Если границы не видно, оставляем кадр как есть."""
    small = image.copy()
    small.thumbnail((300, 300), Image.BOX)
    small = small.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MedianFilter(5))
    level = _otsu(small.histogram())
    mask = small.point(lambda v: 255 if v > level else 0)
    columns = mask.resize((mask.width, 1), Image.BOX).tobytes()
    rows = mask.resize((1, mask.height), Image.BOX).tobytes()
    xs = [i for i, v in enumerate(columns) if v > 255 * share]
    ys = [i for i, v in enumerate(rows) if v > 255 * share]
    if not xs or not ys:
        return image
    kx, ky = image.width / small.width, image.height / small.height
    box = (int(xs[0] * kx), int(ys[0] * ky), int((xs[-1] + 1) * kx), int((ys[-1] + 1) * ky))
    if (box[2] - box[0]) < image.width * 0.25 or (box[3] - box[1]) < image.height * 0.25:
        return image
    return image.crop(box)


def _quick_skew(image: Image.Image) -> float:
    """Угол, при котором строки ложатся ровно: полосы текста и просветы контрастнее всего."""
    small = image.copy()
    small.thumbnail((700, 1000), Image.BOX)
    ink = ImageOps.invert(_flatten(small)).point(lambda v: v if v > 40 else 0)
    # Края бумаги не должны влиять на угол
    ink = ink.crop((ink.width // 8, ink.height // 20, ink.width * 7 // 8, ink.height * 19 // 20))

    def score(angle: float) -> float:
        turned = ink.rotate(angle, Image.BILINEAR)
        rows = turned.convert("F").resize((1, ink.height), Image.BOX).get_flattened_data()
        return pvariance([b - a for a, b in pairwise(rows)])

    best = max((a for a in range(-14, 15)), key=score)
    best = max((best + d / 4 for d in range(-4, 5)), key=score)
    return best


def prepare(image: Image.Image) -> Image.Image:
    """Чек крупно, ровными строками, чёрным по белому."""
    image = _denoise(image)
    image = image.resize((WORK_WIDTH, max(1, image.height * WORK_WIDTH // image.width)),
                         Image.LANCZOS)
    flat = _crop_text(_straighten(_flatten(image)))
    height = max(1, min(flat.height * TEXT_WIDTH // flat.width, 7000))
    flat = ImageOps.autocontrast(flat.resize((TEXT_WIDTH, height), Image.LANCZOS), cutoff=(1, 40))
    return ImageOps.expand(_cut_sides(_follow_curve(_follow_curve(flat))), 20, 255)


def overview(image: Image.Image) -> Image.Image:
    """Весь кадр без обрезки, чтобы найти на нём слова."""
    scale = min(3.0, max(1700 / image.width, 2200 / image.height))
    size = (round(image.width * scale), round(image.height * scale))
    return ImageOps.autocontrast(_flatten(_denoise(image).resize(size, Image.LANCZOS)), cutoff=(1, 40))


def text_area(boxes: list[tuple[int, int, int, int]], size: tuple[int, int]):
    """Чек там, где слова идут сплошной колонкой. Случайные «слова» в узоре фона не в счёт."""
    def band(spans: list[tuple[int, int]], length: int, share: float) -> tuple[int, int]:
        bins = 60
        weight = [0] * bins
        for a, b in spans:
            for i in range(a * bins // length, min(bins - 1, (b - 1) * bins // length) + 1):
                weight[i] += 1
        smooth = [sum(weight[max(0, i - 1):i + 2]) for i in range(bins)]
        first = last = max(range(bins), key=smooth.__getitem__)
        enough = smooth[first] * share
        # Между названиями и ценами бывает широкий пустой промежуток, его перешагиваем
        gap = 26
        while near := [i for i in range(max(0, first - gap), first) if smooth[i] > enough]:
            first = near[0]
        while near := [i for i in range(last + 1, min(bins, last + gap + 1)) if smooth[i] > enough]:
            last = near[-1]
        return first * length // bins, (last + 1) * length // bins

    left, right = band([(b[0], b[2]) for b in boxes], size[0], 0.12)
    inside = [b for b in boxes if left <= (b[0] + b[2]) / 2 <= right]
    top, bottom = min(b[1] for b in inside), max(b[3] for b in inside)
    pad = (right - left) // 25
    return (max(0, left - pad), max(0, top - 2 * pad),
            min(size[0], right + pad), min(size[1], bottom + 2 * pad))


def _straighten(flat: Image.Image) -> Image.Image:
    """Бумага изгибается, поэтому наклон у верха и низа чека разный: меряем его по полосам."""
    whole = _skew(flat)
    count = max(1, min(10, flat.height * 2 // flat.width))
    step = flat.height / count
    angles = []
    for i in range(count):
        top, bottom = int(max(0, (i - 0.2) * step)), int(min(flat.height, (i + 1.2) * step))
        angle = _skew(flat.crop((0, top, flat.width, bottom)), whole)
        angles.append(((i + 0.5) * step, angle))
    # Соседние полосы не могут резко отличаться: берём медиану из трёх
    smooth = [(y, sorted(a for _, a in angles[max(0, i - 1):i + 2])[len(angles[max(0, i - 1):i + 2]) // 2])
              for i, (y, _) in enumerate(angles)]

    def slope(y: float) -> float:
        if y <= smooth[0][0]:
            return math.tan(math.radians(smooth[0][1]))
        for (y0, a0), (y1, a1) in pairwise(smooth):
            if y <= y1:
                return math.tan(math.radians(a0 + (a1 - a0) * (y - y0) / (y1 - y0)))
        return math.tan(math.radians(smooth[-1][1]))

    half, margin = flat.width / 2, int(flat.width * 0.12)
    mesh, rows = [], list(range(-margin, flat.height + margin, 20))
    for y in rows:
        a, b = slope(y) * half, slope(y + 20) * half
        mesh.append(((0, y + margin, flat.width, y + margin + 20),
                     (0, y - a, 0, y + 20 - b, flat.width, y + 20 + b, flat.width, y + a)))
    return flat.transform((flat.width, flat.height + 2 * margin), Image.MESH, mesh,
                          Image.BICUBIC, fillcolor=255)


def _ink(flat: Image.Image) -> Image.Image:
    return ImageOps.invert(flat).point(lambda v: v if v > 60 else 0)


def _profile(ink: Image.Image, left: int, right: int) -> list[float]:
    """Сколько чернил в каждой строке точек между left и right."""
    part = ink.crop((left, 0, right, ink.height)).convert("F")
    return list(part.resize((1, ink.height), Image.BOX).get_flattened_data())


def _follow_curve(flat: Image.Image) -> Image.Image:
    """Мятая бумага: сдвигаем соседние столбцы так, чтобы строки в них совпали."""
    columns, window, step, reach = 10, 260, 90, 14
    width, height = flat.size
    if height < window:
        return flat
    ink, wide = _ink(flat), width / columns
    profiles = []
    for c in range(columns):
        profile = _profile(ink, int(c * wide), int((c + 1) * wide))
        mean = sum(profile) / height
        profiles.append([v - mean for v in profile])

    scores = []  # для каждого окна и пары столбцов: насколько подходит каждый сдвиг
    for y in range(0, height, step):
        row = []
        for a, b in pairwise(profiles):
            fit = []
            for shift in range(-reach, reach + 1):
                low = max(0, y - window // 2, -shift)
                high = min(height, y + window // 2, height - shift)
                fit.append(math.sumprod(a[low:high], b[low + shift:high + shift]))
            top = max(map(abs, fit)) or 1
            row.append([v / top for v in fit])
        scores.append(row)

    offsets = []
    for k in range(len(scores)):
        line = [0.0]
        for c in range(columns - 1):
            near = [scores[i][j] for i in range(max(0, k - 1), min(len(scores), k + 2))
                    for j in range(max(0, c - 1), min(columns - 1, c + 2))]
            total = [sum(v) for v in zip(*near, strict=True)]
            best = max(range(len(total)), key=lambda i: (total[i], -abs(i - reach)))
            line.append(line[-1] + best - reach)
        middle = sum(line) / columns
        offsets.append([v - middle for v in line])

    def offset(y: int, c: int) -> float:
        k = min(y / step, len(offsets) - 1)
        low, high = offsets[int(k)][c], offsets[min(int(k) + 1, len(offsets) - 1)][c]
        return low + (high - low) * (k - int(k))

    xs = [0, *(int((c + 0.5) * wide) for c in range(columns)), width]
    index = [0, *range(columns), columns - 1]
    mesh = []
    for y in range(0, height, 30):
        end = min(height, y + 30)
        for (x0, c0), (x1, c1) in pairwise(zip(xs, index, strict=True)):
            mesh.append(((x0, y, x1, end), (x0, y + offset(y, c0), x0, end + offset(end, c0),
                                            x1, end + offset(end, c1), x1, y + offset(y, c1))))
    return flat.transform(flat.size, Image.MESH, mesh, Image.BICUBIC, fillcolor=255)


def _pitch(profile: list[float], low: int = 12, high: int = 140) -> int | None:
    """Шаг строк в точках: на таком расстоянии рисунок чернил повторяется."""
    height = len(profile)
    mean = sum(profile) / height
    centred = [v - mean for v in profile]
    repeat = {k: math.sumprod(centred[:height - k], centred[k:])
              for k in range(low, min(high, height // 2))}
    peaks = [k for k in repeat if repeat[k] >= repeat.get(k - 1, repeat[k] + 1)
             and repeat[k] >= repeat.get(k + 1, repeat[k] + 1) and repeat[k] > 0]
    if not peaks:
        return None
    strong = max(repeat[k] for k in peaks) * 0.55
    return next(k for k in peaks if repeat[k] >= strong)


def _cut_sides(flat: Image.Image) -> Image.Image:
    """Поля чека — пустые полосы слева и справа от текста, чуть наискосок. Всё за ними — стол."""
    cell, parts = 5, 24
    width, height = flat.width // cell, flat.height
    grid = _ink(flat).convert("F").resize((width, parts), Image.BOX)
    pixels = list(grid.get_flattened_data())
    rows = [pixels[i * width:(i + 1) * width] for i in range(parts)]
    inked = [i for i, row in enumerate(rows)
             if max(row[width * 3 // 10:width * 7 // 10]) > 3]  # пустые места ничего не доказывают
    if len(inked) < 4:
        return flat
    share_of = [i / (parts - 1) for i in inked]
    rows = [rows[i] for i in inked]
    parts = len(rows)
    middle = sorted(v for row in rows for v in row[width * 3 // 10:width * 7 // 10])
    typical = middle[len(middle) // 2]
    if typical < 1:
        return flat
    limit = typical * 0.12
    empty = [[max(row[max(0, x - 1):x + 2]) < limit for x in range(width)] for row in rows]

    def edge(side: range, share: float) -> tuple[int, int] | None:
        """Ближайшая к середине прямая, почти вся идущая по пустому месту."""
        for near in side:
            best = None
            for tilt in range(-width // 7, width // 7 + 1):
                ends = (near - tilt / 2, near + tilt / 2)
                if min(ends) < 0 or max(ends) > width - 1:
                    continue
                hits = sum(empty[i][round(ends[0] + (ends[1] - ends[0]) * share_of[i])]
                           for i in range(parts))
                if hits >= parts * share and (best is None or hits > best[0]):
                    best = (hits, ends)
            if best:
                return best[1]
        return None

    shares = (0.95, 0.85, 0.75)  # край бумаги местами загнут, поэтому уступаем постепенно
    left = next((e for s in shares if (e := edge(range(width * 3 // 10, -1, -1), s))), (0, 0))
    right = next((e for s in shares if (e := edge(range(width * 7 // 10, width), s))),
                 (width - 1, width - 1))
    (l0, l1), (r0, r1) = [(a * cell, b * cell) for a, b in (left, right)]
    wide = int(max(r0 - l0, r1 - l1)) + cell
    part = flat.transform((wide, height), Image.QUAD, (l0, 0, l1, height, r1 + cell, height,
                                                      r0 + cell, 0), Image.BICUBIC, fillcolor=255)
    return part.resize((TEXT_WIDTH, max(1, height * TEXT_WIDTH // wide)), Image.LANCZOS)


def text_lines(flat: Image.Image, left: float = 0.02, right: float = 0.98) -> list[tuple[int, int]]:
    """Верх и низ каждой строки. На чеках строки почти слипаются, и Tesseract сам их путает."""
    profile = _profile(_ink(flat), int(flat.width * left), int(flat.width * right))
    height = len(profile)
    pitch = _pitch(profile)
    if not pitch:
        return [(0, height)]
    # Режем там, где меньше всего чернил, шагом около одной строки
    cost, back = [0.0] * (height + 1), [0] * (height + 1)
    # Шаг слегка плывёт из-за перспективы и разных шрифтов
    window = pitch * 14
    steps = []
    for y in range(0, height, window // 2):
        part = profile[max(0, y - window // 2):y + window // 2]
        local = _pitch(part, int(pitch * 0.75), int(pitch * 1.4)) or pitch
        steps.append([(s, 0.15 * (s - local) ** 2 / local)
                      for s in range(int(local * 0.75), int(local * 1.35) + 1)])
    for y in range(1, height + 1):
        best = min(((cost[y - s] + extra, y - s) for s, extra in steps[min(y // (window // 2), len(steps) - 1)]
                    if s <= y), default=(0.0, 0))
        cost[y], back[y] = best[0] + profile[min(y, height - 1)], best[1]
    y = min(range(max(1, height - pitch), height + 1), key=cost.__getitem__)
    cuts = [y]
    while y > 0:
        y = back[y]
        cuts.append(y)
    return [(a, b) for a, b in pairwise(reversed(cuts)) if max(profile[a:b]) > 1]


def _denoise(image: Image.Image) -> Image.Image:
    """Зерно от плохого света размываем, чёткий снимок не трогаем."""
    x, y = image.width // 4, image.height // 4
    middle = image.crop((x, y, x * 3, y * 3))
    grain = ImageStat.Stat(ImageChops.difference(middle, middle.filter(ImageFilter.MedianFilter(3))))
    level = grain.median[0]
    return image.filter(ImageFilter.GaussianBlur(min(1.2, level / 6))) if level >= 3 else image


def _otsu(histogram: list[int]) -> int:
    total, weighted = sum(histogram), sum(i * n for i, n in enumerate(histogram))
    count = acc = best = level = 0
    for i, n in enumerate(histogram):
        count += n
        acc += i * n
        if 0 < count < total:
            between = (weighted * count - acc * total) ** 2 / (count * (total - count))
            if between > best:
                best, level = between, i
    return level


def _flatten(image: Image.Image) -> Image.Image:
    """Делим на яркость бумаги вокруг: тень и стол становятся белыми."""
    k = max(1, image.width // 160)
    small = image.resize((max(1, image.width // k), max(1, image.height // k)), Image.BOX)
    light = small.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(4))
    light = light.resize(image.size, Image.BICUBIC)
    return ImageMath.lambda_eval(
        lambda a: a["convert"](a["min"](a["image"] * 255 / a["max"](a["light"], 1), 255), "L"),
        image=image, light=light)


def _skew(flat: Image.Image, near: float | None = None) -> float:
    """Угол, при котором строки ложатся ровно: полосы текста и просветы контрастнее всего."""
    small = flat.copy()
    small.thumbnail((700, 1400), Image.BOX)
    ink = ImageOps.invert(small).point(lambda v: v if v > 40 else 0)
    ink = ink.crop((ink.width // 8, 0, ink.width * 7 // 8, ink.height))

    def score(angle: float) -> float:
        turned = ink.rotate(angle, Image.BILINEAR)
        rows = turned.convert("F").resize((1, ink.height), Image.BOX).get_flattened_data()
        return pvariance([b - a for a, b in pairwise(rows)])

    if near is None:
        near = max(range(-15, 16), key=score)
        return max((near + d / 4 for d in range(-4, 5)), key=score)
    return max((near + d / 2 for d in range(-10, 11)), key=score)


def _crop_text(flat: Image.Image) -> Image.Image:
    """Обрезаем поля, чтобы размер букв не зависел от того, сколько стола в кадре."""
    small = flat.resize((max(1, flat.width // 4), max(1, flat.height // 4)), Image.BOX)
    ink = small.filter(ImageFilter.MedianFilter(3)).point(lambda v: 255 if v < 170 else 0)
    columns = ink.resize((ink.width, 1), Image.BOX).tobytes()
    xs = [i for i, v in enumerate(columns) if v > 6]
    if not xs or xs[-1] - xs[0] < small.width * 0.3:
        return flat
    return flat.crop((max(0, xs[0] * 4 - 16), 0, min(flat.width, xs[-1] * 4 + 20), flat.height))
