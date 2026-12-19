"""Автоматическая проверка ответа ученика."""
from __future__ import annotations

from dataclasses import dataclass

from .balance import imbalance, is_balanced, reduce_coefs
from .formula import FormulaError, normalize_formula, parse_formula

WATER = "H2O"
Reference = tuple[dict[str, int], dict[str, int]]


@dataclass
class GradeResult:
    score: float          # доля от максимума: 1, partial или 0
    verdict: str          # correct / partial / wrong / empty
    feedback: str
    ref_index: int = 0    # какой из допустимых ответов оказался ближайшим


@dataclass
class AnswerChecks:
    """Независимые признаки ответа. None означает, что проверка неприменима."""
    imbalance: dict[str, int] | None
    elements: bool | None
    substances: bool
    coefficients: bool | None
    left_only: tuple[str, ...] = ()
    right_only: tuple[str, ...] = ()

    @property
    def balanced(self) -> bool | None:
        return None if self.imbalance is None else not self.imbalance


def collect_side(rows) -> tuple[dict[str, int], list[str]]:
    """Строки ответа [{"c": "2", "f": "H2"}] -> {формула: коэф}. Пустые строки пропускаются."""
    out: dict[str, int] = {}
    problems = []
    for row in rows or []:
        f = (row.get("f") or "").strip()
        c = str(row.get("c") or "").strip()
        if not f:
            continue
        try:
            key = parse_formula(f).text
        except FormulaError as e:
            problems.append(f"«{f}»: {e}")
            key = normalize_formula(f)
        if c == "":
            n = 1
        elif c.isdecimal() and int(c) > 0:
            n = int(c)
        else:
            problems.append(f"неверный коэффициент «{c}» у {f}")
            n = 0
        out[key] = out.get(key, 0) + n
    return out, problems


def _same_substances(left, right, ref_l, ref_r):
    return left.keys() == ref_l.keys() and right.keys() == ref_r.keys()


def answer_checks(answer: dict, references: list[Reference]) -> AnswerChecks | None:
    """Баланс проверяем в самом ответе, состав обеих сторон — по одному допустимому варианту."""
    left, p1 = collect_side(answer.get("L"))
    right, p2 = collect_side(answer.get("R"))
    if not left and not right:
        return None

    try:
        lf = [parse_formula(f) for f in left]
        rf = [parse_formula(f) for f in right]
    except FormulaError:
        return AnswerChecks(None, None, False, None)

    diff = None
    if left and right and not (p1 or p2):
        diff = imbalance(lf, rf, [*left.values(), *right.values()])

    def elements(formulas):
        return {el for f in formulas for el in f.atoms}

    left_elements, right_elements = elements(lf), elements(rf)
    substances = any(_same_substances(left, right, ref_l, ref_r) for ref_l, ref_r in references)
    same_elements = substances or any(
        left_elements == elements(map(parse_formula, ref_l))
        and right_elements == elements(map(parse_formula, ref_r))
        for ref_l, ref_r in references
    )
    return AnswerChecks(
        imbalance=diff, elements=same_elements, substances=substances,
        coefficients=(not (p1 or p2) and (left, right) in references) if substances else None,
        left_only=tuple(sorted(left_elements - right_elements)),
        right_only=tuple(sorted(right_elements - left_elements)),
    )


def grade(answer: dict, references: list[Reference], partial: float = 0.5) -> GradeResult:
    """answer = {"L": [...], "R": [...]}; references — список (реагенты, продукты) {формула: коэф}."""
    left, p1 = collect_side(answer.get("L"))
    right, p2 = collect_side(answer.get("R"))
    problems = p1 + p2
    if not left and not right:
        return GradeResult(0, "empty", "Ответ не дан.")

    best = None
    for idx, (ref_l, ref_r) in enumerate(references):
        res = _grade_one(left, right, ref_l, ref_r, partial)
        res.ref_index = idx
        # При отключённом половинном балле совпадение веществ тоже даёт ноль.
        if (best is None or res.score > best.score
                or (res.score == best.score and best.verdict == "wrong" and res.verdict == "partial")):
            best = res
    if problems:
        best.feedback += " Замечания: " + "; ".join(problems) + "."
    return best


def _grade_one(left, right, ref_l, ref_r, partial) -> GradeResult:
    if _same_substances(left, right, ref_l, ref_r):
        keys = [("L", k) for k in sorted(ref_l)] + [("R", k) for k in sorted(ref_r)]
        mine = [(left if s == "L" else right)[k] for s, k in keys]
        ref = [(ref_l if s == "L" else ref_r)[k] for s, k in keys]
        if mine == ref:
            return GradeResult(1.0, "correct", "Верно.")
        if all(mine) and reduce_coefs(mine) == reduce_coefs(ref):
            return GradeResult(partial, "partial",
                               "Вещества верны, уравнение уравнено, но коэффициенты не наименьшие.")
        if all(mine) and _balanced(keys, mine):
            return GradeResult(partial, "partial",
                               "Вещества верны, уравнение уравнено, но коэффициенты отличаются от ожидаемых.")
        return GradeResult(partial, "partial", "Вещества верны, но коэффициенты расставлены неверно.")

    def no_water(d):
        return {k for k in d if k != WATER}

    if no_water(left) == no_water(ref_l) and no_water(right) == no_water(ref_r):
        return GradeResult(0, "wrong", "Набор веществ верен, но ошибка с водой (наличие или сторона уравнения).")
    return GradeResult(0, "wrong", "Набор веществ не совпадает с ожидаемым.")


def _balanced(keys, coefs) -> bool:
    try:
        lf = [parse_formula(k) for s, k in keys if s == "L"]
        rf = [parse_formula(k) for s, k in keys if s == "R"]
    except FormulaError:
        return False
    n = len(lf)
    return is_balanced(lf, rf, coefs[:n] + coefs[n:])
