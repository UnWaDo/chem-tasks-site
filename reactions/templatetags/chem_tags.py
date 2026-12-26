from django import template
from django.utils.safestring import mark_safe

from chem.equation import term_html
from chem.formula import formula_html as _formula_html
from chem.grading import answer_checks

register = template.Library()


@register.filter
def formula(text):
    return mark_safe(_formula_html(text or ""))


@register.simple_tag
def term(coef, formula, note="", mark="", show_coef=True):
    return mark_safe(term_html(coef, formula, note, mark, show_coef))


@register.inclusion_tag("_answer_checks.html")
def answer_badges(data, item):
    """Вычисляем значки и для старых работ, не меняя сохранённую оценку."""
    refs = [item.reaction, *item.alternatives.all()]
    checks = answer_checks(data or {}, [r.reference() for r in refs],
                           ignore_brackets=item.effective("ignore_brackets"))
    if not checks:
        return {}
    badges = [
        ("balance", "Баланс", checks.balanced,
         "Число атомов каждого элемента и суммарный заряд слева и справа должны совпадать."),
        ("elements", "Элементы", checks.elements,
         "Набор элементов с каждой стороны сравнивается с допустимыми ответами без учёта числа атомов."),
        ("substances", "Вещества", checks.substances,
         "Формулы реагентов и продуктов сравниваются с допустимыми ответами без учёта коэффициентов."),
    ]
    if checks.coefficients is not None:
        badges.append(("coefficients", "Коэффициенты", checks.coefficients,
                       "Коэффициенты сравниваются с допустимыми ответами для этих веществ."))
    return {"badges": badges, "checks": checks}


@register.filter
def get(d, key):
    try:
        return d.get(key)
    except AttributeError:
        return None


@register.filter
def score(v):
    """0.5 -> «0,5», 1.0 -> «1»."""
    if v is None:
        return "—"
    v = round(float(v), 2)
    return (str(int(v)) if v == int(v) else str(v)).replace(".", ",")


@register.filter
def attr(obj, name):
    return getattr(obj, name, None)


@register.filter
def tristate(v):
    """None/True/False -> ""/"1"/"0" для полей формы."""
    return "" if v is None else ("1" if v else "0")


@register.filter
def markup(text):
    """Подпись с разметкой индексов _(…) / ^(…) -> HTML."""
    from chem.equation import markup_html
    return mark_safe(markup_html(text or "", auto_sub=False))
