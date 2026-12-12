"""Чтение первого листа таблицы реакций. Фильтры и оформление не влияют на отбор."""
from zipfile import ZipFile

from django.core import signing
from openpyxl import load_workbook

from chem.equation import EquationError, parse_equation

HEADERS = ("Уравнение", "Комментарий", "Теги", "Источник")
MAX_ROWS = 5000
SALT = "reactions.xlsx"


class TableError(ValueError):
    """Ошибка файла, при которой нельзя показать таблицу для проверки."""


def _read_rows(upload):
    if upload.size > 5 * 1024 * 1024:
        raise TableError("Размер файла Excel не должен превышать 5 МБ.")
    with ZipFile(upload) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > 20 * 1024 * 1024:
            raise TableError("Таблица слишком велика после распаковки. Разделите её на несколько файлов.")
    book = load_workbook(upload, read_only=True, keep_links=False)
    try:
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        rows = []
        size = 0
        for n, cells in enumerate(sheet.iter_rows(max_col=4), 1):
            if n > MAX_ROWS + 1:
                raise TableError(f"За один раз можно загрузить до {MAX_ROWS} строк после заголовка.")
            values = [str(c.value).strip() if c.value is not None else "" for c in cells]
            if n == 1:
                if [v.lower().replace("тэги", "теги") for v in values] != [h.lower() for h in HEADERS]:
                    raise TableError("В первой строке первого листа ожидаются столбцы «Уравнение», "
                                     "«Комментарий», «Теги», «Источник» именно в таком порядке.")
                continue
            if any(c.data_type in ("f", "e") for c in cells):
                raise TableError(f"В строке {n} есть формула Excel или ошибка ячейки. Вставьте значения текстом.")
            if not any(values) or values[0].startswith("#"):
                continue
            # В книге один и тот же длинный текст может храниться всего один раз.
            size += sum(map(len, values))
            if size > 4_000_000:
                raise TableError("Слишком много текста. Разделите таблицу на несколько файлов.")
            rows.append([n, *values])
        return rows
    finally:
        book.close()


def read_table(upload):
    """Подписываем данные для возврата из предпросмотра без хранения книги на сервере."""
    try:
        rows = _read_rows(upload)
    except TableError:
        raise
    except Exception as exc:
        # У повреждённых архивов, XML и стилей разные исключения библиотек.
        raise TableError("Не удалось прочитать файл Excel. Проверьте, что это книга .xlsx без пароля.") from exc
    token = signing.dumps(rows, salt=SALT, compress=True)
    if len(token) > 2_000_000:
        raise TableError("Слишком много данных для сохранения. Разделите таблицу на несколько файлов.")
    return rows, token


def restore_table(token):
    try:
        return signing.loads(token, salt=SALT)
    except signing.BadSignature as exc:
        raise TableError("Данные предпросмотра повреждены. Загрузите таблицу заново.") from exc


def table_lines(rows):
    for n, line, comment, tags, source in rows:
        names = list(dict.fromkeys(" ".join(t.split()) for t in tags.split(";") if t.strip()))
        try:
            if not line:
                raise EquationError("Не заполнено уравнение.")
            if len(line) > 2000 or len(line.splitlines()) > 1:
                raise EquationError("Запишите одно уравнение в одну строку длиной до 2000 знаков.")
            if any(len(name) > 60 for name in names):
                raise EquationError("Длина одного тэга не должна превышать 60 знаков. Разделите тэги точкой с запятой.")
            result = parse_equation(line)
            if (len(result.signature()) > 1000 or max(len(result.above), len(result.below)) > 200
                    or any(max(len(t.formula.text), len(t.note)) > 120 for t in result.terms)):
                raise EquationError("Слишком длинное уравнение, формула, пояснение или условие.")
            if max(result.coefficients) > 2147483647:
                raise EquationError("Слишком большой коэффициент.")
        except EquationError as exc:
            result = exc
        yield n, line, result, {"comment": comment, "source": source, "tags": names}
