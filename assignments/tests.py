from datetime import timedelta
from io import BytesIO

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from accounts.models import SiteInfo, StudentGroup
from accounts.utils import create_students
from reactions.models import Reaction, Tag

from .logic import answer_form, find_ambiguities, item_view
from .models import Answer, Appeal, Assignment, AssignmentItem, Submission


class ExcelImportTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_user("teacher-xlsx", is_staff=True))
        self.url = reverse("reaction_import")

    def book(self, *rows, header=("Уравнение", "Комментарий", "Теги", "Источник")):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(header)
        for row in rows:
            sheet.append(row)
        sheet.row_dimensions[2].hidden = True
        other = workbook.create_sheet()
        other.append(header)
        other.append(["2Na + Cl2 → 2NaCl"])
        workbook.active = 1
        data = BytesIO()
        workbook.save(data)
        return SimpleUploadedFile("Реакции.XLSX", data.getvalue())

    def test_preview_and_selected_rows(self):
        common = Tag.objects.create(name="Общий")
        upload = self.book(
            ["H2 + O2 → H2O", "Первая\n<пример>", "Водород; ОВР; общий", "Книга А\nС. 42"],
            [],
            ["# пропустить"],
            ["O2 + H2 → H2O", "", "Лишний"],
            ["ошибка"],
            ["", "Без уравнения"],
            ["Fe + S →^(t°) FeS", None, "Железо, сера; овр"],
            ["C + O2 → CO2", None, "Пропуск"],
        )
        response = self.client.post(self.url, {"file": upload, "tags": [common.pk], "text": "не используется"})
        self.assertContains(response, "&lt;пример&gt;")
        self.assertContains(response, "Книга А")
        self.assertContains(response, 'name="table"')
        rows = response.context["rows"]
        self.assertEqual([r["n"] for r in rows], [2, 5, 6, 7, 8, 9])
        self.assertEqual(rows[1]["batch_dup"], 2)
        self.assertFalse(rows[1]["include"])
        self.assertEqual(response.context["stats"]["errors"], 2)
        self.assertFalse(Reaction.objects.exists())
        self.assertEqual(Tag.objects.count(), 1)
        result = self.client.post(self.url, {
            "step": "save", "table": response.context["table"], "tags": [common.pk],
            "include_2": "1", "choice_2": "opt0", "include_6": "1", "include_8": "1",
        })
        self.assertRedirects(result, reverse("reaction_list"))
        first, second = Reaction.objects.order_by("pk")
        self.assertEqual(first.reference(), ({"H2": 2, "O2": 1}, {"H2O": 2}))
        self.assertEqual(first.comment, "Первая\n<пример>")
        self.assertEqual(first.source, "Книга А\nС. 42")
        self.assertEqual(second.above, "t°")
        self.assertEqual(second.source, "")
        self.assertEqual(set(first.tags.values_list("name", flat=True)), {"Водород", "Общий", "ОВР"})
        self.assertEqual(set(second.tags.values_list("name", flat=True)), {"Железо, сера", "Общий", "ОВР"})
        self.assertEqual(Tag.objects.count(), 4)
        listing = self.client.get(reverse("reaction_list"), {"q": "книга а"})
        self.assertEqual(list(listing.context["page"]), [first])
        edit = reverse("reaction_edit", args=[first.pk])
        self.assertContains(self.client.get(edit), "Книга А")
        self.client.post(edit, {"text": first.text(), "source": "Книга Б"})
        first.refresh_from_db()
        self.assertEqual(first.source, "Книга Б")
        duplicate = self.client.post(self.url, {"file": self.book(["2H2 + O2 → 2H2O"])})
        self.assertFalse(duplicate.context["rows"][0]["include"])
        self.assertEqual(duplicate.context["stats"]["dups"], 1)

    def test_large_table(self):
        upload = self.book(*([f"Fe + S →^(опыт {n}) FeS", "", "Железо"] for n in range(1001)))
        preview = self.client.post(self.url, {"file": upload})
        data = {"step": "save", "table": preview.context["table"]}
        data.update({f"include_{r['n']}": "1" for r in preview.context["rows"] if r["include"]})
        response = self.client.post(self.url, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Reaction.objects.count(), 1001)
        self.assertEqual(Tag.objects.get().reactions.count(), 1001)
        self.assertEqual(Reaction.objects.last().reference(), ({"Fe": 1, "S": 1}, {"FeS": 1}))

    def test_invalid_uploads(self):
        for upload, message in [
            (SimpleUploadedFile("bad.xlsx", b"???"), "Не удалось прочитать"),
            (self.book(["H2"], header=["Уравнение", "Теги"]), "ожидаются столбцы"),
            (self.book(["H2", "=1+2"]), "строке 2"),
            (self.book(), "Не найдено"),
        ]:
            with self.subTest(message=message):
                self.assertContains(self.client.post(self.url, {"file": upload}), message)
        result = self.client.post(self.url, {"step": "save", "table": "подмена", "include_2": "1"})
        self.assertContains(result, "Загрузите таблицу заново")
        self.assertFalse(Reaction.objects.exists())

    def test_text_upload_still_works(self):
        upload = SimpleUploadedFile("test.txt", "# строка\nFe + S = FeS".encode("cp1251"))
        response = self.client.post(self.url, {"file": upload})
        self.assertEqual(response.context["rows"][0]["n"], 2)
        self.assertNotContains(response, 'name="table"')
        self.assertContains(response, "# строка")


class FlowTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user("teacher", password="pass12345", is_staff=True)
        self.group = StudentGroup.objects.create(name="10А")
        self.creds = create_students(self.group, ["Иванов Иван", "Иванов Илья", "Петрова Мария"])
        self.client.force_login(self.teacher)

    def import_text(self, text, new_tags=""):
        r = self.client.post(reverse("reaction_import"), {"text": text, "new_tags": new_tags, "step": "preview"})
        self.assertEqual(r.status_code, 200)
        rows = r.context["rows"]
        data = {"text": text, "new_tags": new_tags, "step": "save"}
        for row in rows:
            if row["include"]:
                data[f"include_{row['n']}"] = "1"
                data[f"choice_{row['n']}"] = row["choice"]
        self.client.post(reverse("reaction_import"), data)
        return rows

    def test_logins(self):
        logins = [c["login"] for c in self.creds]
        self.assertEqual(logins, ["ivanov.i", "ivanov.i2", "petrova.m"])
        self.client.logout()
        ok = self.client.login(username=self.creds[0]["login"], password=self.creds[0]["password"])
        self.assertTrue(ok)

    def test_public_site_information(self):
        visitor = Client()
        self.assertContains(visitor.get(reverse("login")), reverse("about"))
        about = visitor.get(reverse("about"))
        self.assertContains(about, "Мезенцев Игорь Александрович")
        self.assertContains(about, "mailto:mezentsev.igor@gmail.com")
        self.assertContains(about, "https://t.me/unwado")
        self.assertContains(about, reverse("policy"))
        self.assertContains(visitor.get(reverse("policy")), "хранятся до ручного удаления")
        info = SiteInfo.objects.get()
        self.teacher.is_superuser = True
        self.teacher.save(update_fields=["is_superuser"])
        self.client.post(reverse("admin:accounts_siteinfo_change", args=[info.pk]), {
            "about": "Описание <пример>", "operator": "Ответственный", "email": "chem@example.org",
            "contact_url": "", "policy": "Обновлённая политика", "_save": "1",
        })
        self.assertContains(visitor.get(reverse("about")), "Описание &lt;пример&gt;")
        policy = visitor.get(reverse("policy"))
        self.assertContains(policy, "Обновлённая политика")
        self.assertContains(policy, "mailto:chem@example.org")

    def test_nickname_controls(self):
        st, peer, _ = list(self.group.students.order_by("pk"))
        self.assertNotEqual(st.nickname, peer.nickname)
        student = self.student_client()
        rename = reverse("student_nickname")
        moderate = reverse("student_action", args=[st.pk])
        student.post(rename, {"nickname": " Аргон ", "student": peer.pk, "nickname_locked": "on"})
        st.refresh_from_db()
        self.assertEqual(st.nickname, "Аргон")
        self.assertFalse(st.nickname_locked)
        for invalid in [" ", "я" * 33, peer.nickname.lower(), "<тег>"]:
            student.post(rename, {"nickname": invalid})
            st.refresh_from_db()
            self.assertEqual(st.nickname, "Аргон")
        self.assertContains(self.client.get(reverse("group_detail", args=[self.group.pk])), st.nickname)
        self.client.post(moderate, {"action": "nickname", "nickname": "Кварц", "nickname_locked": "on"})
        student.post(moderate, {"action": "nickname", "nickname": "Обход"})
        student.post(rename, {"nickname": "Обход"})
        st.refresh_from_db()
        self.assertTrue(st.nickname_locked)
        self.assertEqual(st.nickname, "Кварц")
        self.assertNotContains(student.get(reverse("class_statistics")), 'name="nickname"')
        self.client.post(moderate, {"action": "nickname", "nickname": "Кварц"})
        student.post(rename, {"nickname": "Неон"})
        st.refresh_from_db()
        self.assertEqual(st.nickname, "Неон")

    def test_statistics_scope_release_and_totals(self):
        own, peer, unused = list(self.group.students.order_by("pk"))
        other = StudentGroup.objects.create(name="10Б")
        create_students(other, ["Из другого класса"])
        stranger = other.students.get()
        future = timezone.now() + timedelta(days=1)

        def assignment(title, group, **options):
            a = Assignment.objects.create(title=title, is_published=options.pop("published", True), **options)
            a.groups.add(group)
            return a

        visible = assignment("Оксиды", self.group)
        manual = assignment("Соли", self.group, results_mode=Assignment.RESULTS_MANUAL)
        dated = assignment("Ионы", self.group, results_mode=Assignment.RESULTS_DATE, results_date=future)
        excluded = [assignment("Чужое задание", other), assignment("Будущее задание", self.group, opens_at=future),
                    assignment("Скрытое задание", self.group, published=False)]
        for a, st, points, released in [
            (visible, own, 0, False), (visible, peer, 2.5, False), (visible, stranger, 42, False),
            (manual, peer, 8, True), (manual, own, 3, True), (dated, peer, 9, False),
        ]:
            Submission.objects.create(assignment=a, student_id=st.user_id, status=Submission.SUBMITTED,
                                      score=points, released=released)
        Submission.objects.create(assignment=visible, student_id=unused.user_id, score=13)
        student = self.student_client()
        url = reverse("class_statistics")
        page = student.get(url)
        self.assertEqual(len(page.context["assignments"]), 3)
        rows = {r["nickname"]: r for r in page.context["rows"]}
        self.assertEqual(rows[own.nickname]["cells"], [0, 3, None])
        self.assertEqual(rows[peer.nickname]["cells"], [2.5, None, None])
        self.assertEqual(rows[peer.nickname]["total"], 2.5)
        self.assertEqual(rows[unused.nickname]["cells"], [None, None, None])
        for value in [peer.full_name, peer.user.username, stranger.nickname, *(a.title for a in excluded)]:
            self.assertNotContains(page, value)
        self.assertContains(page, "2,5")
        manual.results_released = True
        manual.save()
        dated.results_date = timezone.now()
        dated.save()
        rows = student.get(url).context["rows"]
        self.assertEqual(next(r["total"] for r in rows if r["nickname"] == peer.nickname), 19.5)
        self.assertRedirects(Client().get(url), reverse("login") + "?next=" + url)

    def test_credentials_shown_once(self):
        r = self.client.post(reverse("group_detail", args=[self.group.pk]), {"names": "Сидоров Пётр", "prefix": ""}, follow=True)
        self.assertContains(r, "sidorov.p")
        self.assertEqual(len(r.context["creds"][0]["password"]), 8)
        r = self.client.get(reverse("group_credentials", args=[self.group.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.group.students.count(), 4)

    def test_import_isotopes(self):
        self.import_text("H2 + D2 ⇄ H{2H}")
        reaction = Reaction.objects.get()
        self.assertEqual(reaction.text(), "H2 + {2H}2 ⇄ 2H{2H}")
        self.assertIn("<sup>2</sup>H<sub>2</sub>", reaction.html())
        rows = self.import_text("H2 + {2H}2 ⇄ 2HD")
        self.assertTrue(rows[0]["db_dups"])
        self.import_text("H2 + {3H}2 ⇄ 2H{3H}")
        self.assertEqual(Reaction.objects.count(), 2)

    def test_import_balances_and_dedupes(self):
        rows = self.import_text("Al + O2 = Al2O3\nO2 + Al → Al2O3\nH2 + O2 = H2O\nNa + Cl2 = KCl\nbad line")
        self.assertEqual(rows[0]["choice"], "opt0")
        self.assertEqual(rows[1].get("batch_dup"), 1)
        self.assertIn("error", rows[4])
        self.assertEqual(Reaction.objects.count(), 2)  # Al+O2 и H2+O2; KCl не уравнивается
        al = Reaction.objects.get(components__formula="Al2O3")
        self.assertEqual([c.coef for c in al.components.all()], [4, 3, 2])
        rows = self.import_text("4Al + 3O2 = 2Al2O3")
        self.assertTrue(rows[0]["db_dups"])
        self.assertEqual(Reaction.objects.count(), 2)
        # другие условия — другая реакция
        self.import_text("4Al + 3O2 =(t) 2Al2O3")
        self.assertEqual(Reaction.objects.count(), 3)

    def make_assignment(self, **kw):
        self.import_text("Cu + HNO3(конц.) → Cu(NO3)2 + NO2 + H2O\n"
                         "Cu + HNO3 → Cu(NO3)2 + NO + H2O\n"
                         "NaOH + HCl = NaCl + H2O")
        a = Assignment.objects.create(title="Тест", created_by=self.teacher, **kw)
        a.groups.add(self.group)
        for i, r in enumerate(Reaction.objects.order_by("id")):
            AssignmentItem.objects.create(assignment=a, reaction=r, position=i)
        return a

    def test_visibility_and_ambiguity(self):
        a = self.make_assignment(show_reactants=True, show_products=False)
        conc, dil, neut = list(a.items.all())
        # «Cu + HNO3» (без пояснения) совпадает с обоими вариантами азотной кислоты
        self.assertEqual([r.pk for r in find_ambiguities(dil)], [conc.reaction_id])
        self.assertEqual(find_ambiguities(neut), [])
        # если показано число продуктов — всё равно совпадает (по 3 продукта)
        dil.show_count = True
        self.assertEqual(len(find_ambiguities(dil)), 1)
        # показали продукт NO — неоднозначность пропадает
        dil.overrides = {"R:NO": True}
        self.assertEqual(find_ambiguities(dil), [])

        neut.hide_water = True
        neut.show_products = True
        v = item_view(neut)
        self.assertEqual([s.formula for s in v.visible("R")], ["NaCl"])
        form = answer_form(v, None)
        self.assertTrue(form["L"]["can_add"] and form["R"]["can_add"])

        # публикация требует решения по неоднозначности
        r = self.client.post(reverse("assignment_publish", args=[a.pk]), {"action": "publish"})
        self.assertIn("check", r["Location"])
        a.refresh_from_db()
        self.assertFalse(a.is_published)
        r = self.client.post(reverse("assignment_check", args=[a.pk]),
                             {f"dec_{dil.pk}_{conc.reaction_id}": "alt",
                              f"dec_{conc.pk}_{dil.reaction_id}": "no", "publish": "1"})
        a.refresh_from_db()
        self.assertTrue(a.is_published)
        self.assertIn(conc.reaction, dil.alternatives.all())

    def student_client(self, idx=0):
        from django.test import Client
        c = Client()
        self.assertTrue(c.login(username=self.creds[idx]["login"], password=self.creds[idx]["password"]))
        return c

    def test_bracket_settings_and_regrade(self):
        self.import_text("Al(OH)3 + KOH = K[Al(OH)4]\nZn(OH)2 + 2NaOH = Na2[Zn(OH)4]")
        settings = {"title": "Комплексы", "groups": [self.group.pk], "results_mode": "immediate",
                    "show_reactants": "on", "partial_credit": "on"}
        new = reverse("assignment_new")
        self.assertContains(self.client.get(new), 'name="ignore_brackets"')
        self.client.post(new, {**settings, "ignore_brackets": "on"})
        a = Assignment.objects.get()
        self.assertTrue(a.ignore_brackets)
        self.client.post(reverse("assignment_add", args=[a.pk]),
                         {"ids": list(Reaction.objects.order_by("pk").values_list("pk", flat=True))})
        first, second = a.items.all()
        detail = reverse("assignment_detail", args=[a.pk])
        self.assertContains(self.client.get(detail), f'name="ignore_brackets_{second.pk}"')
        self.client.post(detail, {f"ignore_brackets_{first.pk}": "", f"ignore_brackets_{second.pk}": "0"})
        self.client.post(reverse("assignment_publish", args=[a.pk]), {"action": "publish"})
        student = self.student_client()
        url = reverse("student_assignment", args=[a.pk])
        student.post(url, {
            "action": "submit",
            f"a_{first.pk}_L_0_f": "Al(OH)3", f"a_{first.pk}_L_1_f": "KOH",
            f"a_{first.pk}_R_0_f": "KAl(OH)4",
            f"a_{second.pk}_L_0_f": "Zn(OH)2", f"a_{second.pk}_L_1_f": "NaOH",
            f"a_{second.pk}_L_1_c": "2", f"a_{second.pk}_R_0_f": "Na2(Zn(OH)4)",
        })
        sub = Submission.objects.get()
        self.assertEqual(list(sub.answers.values_list("verdict", flat=True)), ["correct", "wrong"])
        self.assertEqual(sub.answers.get(item=first).data["R"][0]["f"], "KAl(OH)4")
        for page in (student.get(url), self.client.get(reverse("submission_detail", args=[sub.pk]))):
            self.assertContains(page, 'aria-label="Баланс — верно"', count=2)
            self.assertContains(page, 'aria-label="Вещества — верно"', count=1)
            self.assertContains(page, 'aria-label="Вещества — ошибка"', count=1)
            self.assertContains(page, 'aria-label="Коэффициенты — верно"', count=1)

        self.client.post(reverse("assignment_copy", args=[a.pk]))
        copy = Assignment.objects.exclude(pk=a.pk).get()
        self.assertTrue(copy.ignore_brackets)
        self.assertEqual(list(copy.items.values_list("ignore_brackets", flat=True)), [None, False])

        self.client.post(reverse("assignment_edit", args=[a.pk]), settings)
        self.client.post(detail, {f"ignore_brackets_{second.pk}": "1"})
        regrade = reverse("assignment_regrade", args=[a.pk])
        self.client.post(regrade)
        self.assertEqual(list(sub.answers.values_list("verdict", flat=True)), ["wrong", "correct"])
        self.client.post(detail, {"action": "reset_items"})
        self.client.post(regrade)
        sub.refresh_from_db()
        self.assertEqual(sub.score, 0)
        self.assertEqual(second.reaction.reference()[1], {"Na2[Zn(OH)4]": 1})

    def test_submission_errors_filter(self):
        a = self.make_assignment(is_published=True)
        first, second, third = a.items.all()
        self.student_client().post(reverse("student_assignment", args=[a.pk]), {
            "action": "submit",
            f"a_{first.pk}_L_0_f": "Cu", f"a_{first.pk}_L_1_f": "HNO3", f"a_{first.pk}_L_1_c": "4",
            f"a_{first.pk}_R_0_f": "Cu(NO3)2", f"a_{first.pk}_R_1_f": "NO2", f"a_{first.pk}_R_1_c": "2",
            f"a_{first.pk}_R_2_f": "H2O", f"a_{first.pk}_R_2_c": "2",
            f"a_{third.pk}_L_0_f": "NaOH", f"a_{third.pk}_L_1_f": "HCl",
            f"a_{third.pk}_R_0_f": "NaCl", f"a_{third.pk}_R_0_c": "2", f"a_{third.pk}_R_1_f": "H2O",
        })
        sub = Submission.objects.get()
        full = reverse("submission_detail", args=[sub.pk])
        filtered = full + "?errors=1"
        results = reverse("assignment_results", args=[a.pk])
        self.assertContains(self.client.get(results), f'href="{filtered}"', count=1)
        page = self.client.get(full)
        self.assertEqual(len(page.context["rows"]), 3)
        self.assertContains(page, "Только с ошибками (2)")
        page = self.client.get(filtered)
        self.assertNotContains(page, f'id="item-{first.pk}"')
        self.assertEqual([(r["n"], r["answer"].verdict) for r in page.context["rows"]],
                         [(2, "empty"), (3, "partial")])

        def score(item, points):
            response = self.client.post(filtered, {"action": "score", "answer": sub.answers.get(item=item).pk,
                                                   "manual_score": points})
            self.assertRedirects(response, filtered)

        score(second, "1")
        score(third, "1")
        page = self.client.get(filtered)
        self.assertContains(page, "Ошибок нет")
        self.assertContains(page, "Все реакции (3)")
        self.assertEqual(page.context["rows"], [])
        self.assertNotContains(self.client.get(results), f'href="{filtered}"')
        score(first, "0")
        page = self.client.post(filtered, {"action": "regrade"}, follow=True)
        self.assertEqual([r["n"] for r in page.context["rows"]], [1])
        self.assertEqual(page.context["sub"].score, 2)

    def test_assignment_errors_scope_and_filters(self):
        a = self.make_assignment(is_published=True)
        first, second, third = a.items.all()
        url = reverse("assignment_errors", args=[a.pk])
        self.assertContains(self.client.get(url), "Пока нет сданных работ")
        for client in (Client(), self.student_client()):
            self.assertRedirects(client.get(url), reverse("login") + "?next=" + url, fetch_redirect_response=False)

        one, two, three = self.group.students.order_by("pk")
        s1, s2 = [Submission.objects.create(assignment=a, student_id=st.user_id, status=Submission.SUBMITTED)
                  for st in (one, two)]
        two.group = StudentGroup.objects.create(name="10Б")
        two.save()
        draft = Submission.objects.create(assignment=a, student_id=three.user_id)
        other = Assignment.objects.create(title="Другое задание")
        other_item = AssignmentItem.objects.create(assignment=other, reaction=first.reaction)
        other_sub = Submission.objects.create(assignment=other, student_id=one.user_id, status=Submission.SUBMITTED)
        Answer.objects.create(submission=other_sub, item=other_item, verdict="wrong", feedback="Чужая работа")
        Answer.objects.create(submission=draft, item=first, verdict="wrong", feedback="Черновик")

        Answer.objects.create(submission=s1, item=first, verdict="correct", auto_score=1)
        Answer.objects.create(submission=s2, item=first, verdict="wrong", manual_score=1)
        Answer.objects.create(submission=s1, item=second, verdict="wrong", feedback="Проверьте формулу",
                              data={"L": [{"f": "Cu"}], "R": [{"f": "<script>", "c": "<b>"}]})
        Answer.objects.create(submission=s2, item=second, verdict="correct", auto_score=1,
                              manual_score=0, manual_comment="Уточните условия")
        Answer.objects.create(submission=s1, item=third, verdict="partial", auto_score=0.5,
                              data={"L": [{"f": "NaOH"}, {"f": "HCl"}],
                                    "R": [{"f": "NaCl", "c": "2"}, {"f": "H2O"}]})
        # У второй работы нет записи для третьей реакции — это тоже пропуск.
        results = self.client.get(reverse("assignment_results", args=[a.pk]))
        self.assertContains(results, f'href="{url}"')
        self.assertContains(results, "Все ошибки (4)")
        page = self.client.get(url)
        self.assertEqual(page.context["n_submitted"], 2)
        self.assertEqual(page.context["n_errors"], 4)
        self.assertEqual([(r["section"]["n"], r["sub"].pk, r["verdict"]) for r in page.context["page"]],
                         [(2, s1.pk, "wrong"), (2, s2.pk, "wrong"), (3, s1.pk, "partial"), (3, s2.pk, "empty")])
        self.assertContains(page, f'{reverse("submission_detail", args=[s2.pk])}?errors=1#item-{second.pk}')
        self.assertContains(page, "Реакция № 2", count=1)
        self.assertContains(page, "Оценка учителя", count=1)
        for label in (one.full_name, two.full_name, "10Б", "Проверьте формулу", "Уточните условия",
                      "Нет ответа", "&lt;script&gt;", "&lt;b&gt;", "Коэффициенты — ошибка"):
            self.assertContains(page, label)
        for label in (three.full_name, "Реакция № 1", "Чужая работа", "<script>", "Черновик"):
            self.assertNotContains(page, label)
        filtered = self.client.get(url, {"item": third.pk, "verdict": "partial"})
        self.assertContains(filtered, one.full_name)
        self.assertNotContains(filtered, two.full_name)
        self.assertNotContains(filtered, "Реакция № 2")
        self.assertContains(self.client.get(url, {"item": second.pk, "verdict": "empty"}),
                            "По выбранным условиям ошибок нет")

    def test_assignment_errors_after_manual_grading_and_return(self):
        a = self.make_assignment(is_published=True)
        url = reverse("assignment_errors", args=[a.pk])
        self.student_client().post(reverse("student_assignment", args=[a.pk]), {"action": "submit"})
        sub = Submission.objects.get()
        self.assertEqual(self.client.get(url, {"verdict": "empty"}).context["n_errors"], 3)
        detail = reverse("submission_detail", args=[sub.pk])
        for answer in sub.answers.all():
            self.client.post(detail, {"action": "score", "answer": answer.pk, "manual_score": "1"})
        self.assertContains(self.client.get(url), "В сданных работах нет ошибок")
        self.client.post(detail, {"action": "reset"})
        self.assertContains(self.client.get(url), "Пока нет сданных работ")

    def test_assignment_errors_pagination(self):
        self.import_text("2H2 + O2 = 2H2O")
        a = Assignment.objects.create(title="Вода")
        item = AssignmentItem.objects.create(assignment=a, reaction=Reaction.objects.get())
        users = User.objects.bulk_create([User(username=f"test-{n}") for n in range(51)])
        subs = Submission.objects.bulk_create([
            Submission(assignment=a, student=user, status=Submission.SUBMITTED) for user in users])
        Answer.objects.bulk_create([Answer(submission=sub, item=item, verdict="wrong", data={"R": [{"f": "H2"}]})
                                    for sub in subs])
        url = reverse("assignment_errors", args=[a.pk])
        filters = {"item": item.pk, "verdict": "wrong"}
        page = self.client.get(url, filters)
        self.assertContains(page, f'?item={item.pk}&amp;verdict=wrong&amp;page=2')
        self.assertContains(page, "test-0<")
        self.assertNotContains(page, "test-50<")
        last = self.client.get(url, {**filters, "page": 2})
        self.assertContains(last, "test-50<")
        self.assertEqual(len(last.context["page"]), 1)

    def test_student_flow_grading_appeal_regrade(self):
        a = self.make_assignment(is_published=True, results_mode=Assignment.RESULTS_MANUAL)
        conc, dil, neut = list(a.items.all())
        s = self.student_client()
        r = s.get(reverse("student_assignment", args=[a.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "a_%d_R_0_f" % neut.pk)

        post = {
            "action": "save",
            # концентрированная: верно
            f"a_{conc.pk}_L_0_c": "", f"a_{conc.pk}_L_0_f": "Cu", f"a_{conc.pk}_L_0_t": "fixed",
            f"a_{conc.pk}_L_1_c": "4", f"a_{conc.pk}_L_1_f": "HNO3", f"a_{conc.pk}_L_1_t": "fixed",
            f"a_{conc.pk}_R_0_c": "", f"a_{conc.pk}_R_0_f": "Cu(NO3)2", f"a_{conc.pk}_R_0_t": "extra",
            f"a_{conc.pk}_R_1_c": "2", f"a_{conc.pk}_R_1_f": "NO2", f"a_{conc.pk}_R_1_t": "extra",
            f"a_{conc.pk}_R_5_c": "2", f"a_{conc.pk}_R_5_f": "H2O", f"a_{conc.pk}_R_5_t": "extra",
            # разбавленная: ученик написал продукты концентрированной (уравнено, но не эталон)
            f"a_{dil.pk}_L_0_c": "", f"a_{dil.pk}_L_0_f": "Cu", f"a_{dil.pk}_L_0_t": "fixed",
            f"a_{dil.pk}_L_1_c": "4", f"a_{dil.pk}_L_1_f": "HNO3", f"a_{dil.pk}_L_1_t": "fixed",
            f"a_{dil.pk}_R_0_c": "", f"a_{dil.pk}_R_0_f": "Cu(NO3)2", f"a_{dil.pk}_R_0_t": "extra",
            f"a_{dil.pk}_R_1_c": "2", f"a_{dil.pk}_R_1_f": "NO2", f"a_{dil.pk}_R_1_t": "extra",
            f"a_{dil.pk}_R_2_c": "2", f"a_{dil.pk}_R_2_f": "H2O", f"a_{dil.pk}_R_2_t": "extra",
            # нейтрализация: коэффициенты неверные
            f"a_{neut.pk}_L_0_c": "2", f"a_{neut.pk}_L_0_f": "NaOH", f"a_{neut.pk}_L_0_t": "fixed",
            f"a_{neut.pk}_L_1_c": "", f"a_{neut.pk}_L_1_f": "HCl", f"a_{neut.pk}_L_1_t": "fixed",
            f"a_{neut.pk}_R_0_c": "", f"a_{neut.pk}_R_0_f": "NaCl", f"a_{neut.pk}_R_0_t": "extra",
            f"a_{neut.pk}_R_1_c": "", f"a_{neut.pk}_R_1_f": "H2O", f"a_{neut.pk}_R_1_t": "extra",
        }
        s.post(reverse("student_assignment", args=[a.pk]), post)
        sub = Submission.objects.get(assignment=a)
        self.assertEqual(sub.status, Submission.DRAFT)
        r = s.get(reverse("student_assignment", args=[a.pk]))
        self.assertContains(r, 'value="NO2"')

        post["action"] = "submit"
        s.post(reverse("student_assignment", args=[a.pk]), post)
        sub.refresh_from_db()
        self.assertEqual(sub.status, Submission.SUBMITTED)
        verdicts = {ans.item_id: ans.verdict for ans in sub.answers.all()}
        self.assertEqual(verdicts, {conc.pk: "correct", dil.pk: "wrong", neut.pk: "partial"})
        self.assertEqual(sub.score, 1.5)

        # результаты скрыты до подтверждения учителем
        r = s.get(reverse("student_assignment", args=[a.pk]))
        self.assertFalse(r.context["visible"])
        self.assertNotContains(r, 'class="answer-checks"')
        self.client.post(reverse("assignment_release", args=[a.pk]), {"action": "show"})
        r = s.get(reverse("student_assignment", args=[a.pk]))
        self.assertTrue(r.context["visible"])
        self.assertContains(r, 'aria-label="Баланс — верно"', count=2)
        self.assertContains(r, 'aria-label="Баланс — ошибка"', count=1)
        self.assertContains(r, 'aria-label="Элементы — верно"', count=3)
        self.assertContains(r, 'aria-label="Вещества — ошибка"', count=1)
        self.assertContains(r, 'aria-label="Коэффициенты — ошибка"', count=1)

        # апелляция по разбавленной кислоте
        ans = sub.answers.get(item=dil)
        s.post(reverse("appeal_create", args=[a.pk]), {"answer": ans.pk, "text": "Я считаю, что так тоже верно"})
        ap = Appeal.objects.get()
        self.assertEqual(ap.status, Appeal.OPEN)
        r = self.client.get(reverse("submission_detail", args=[sub.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Набор веществ не совпадает с ожидаемым. (0 б.)")
        self.assertContains(r, 'aria-label="Баланс — верно"', count=2)
        self.assertContains(r, 'aria-label="Вещества — ошибка"', count=1)

        # учитель добавляет концентрированный вариант как допустимый -> перепроверка
        dil.alternatives.add(conc.reaction)
        self.client.post(reverse("assignment_regrade", args=[a.pk]))
        sub.refresh_from_db()
        self.assertEqual(sub.score, 2.5)

        # ручная оценка сохраняется при перепроверке
        nans = sub.answers.get(item=neut)
        self.client.post(reverse("submission_detail", args=[sub.pk]),
                         {"action": "score", "answer": nans.pk, "manual_score": "1", "manual_comment": "ок"})
        self.client.post(reverse("assignment_regrade", args=[a.pk]))
        sub.refresh_from_db()
        self.assertEqual(sub.score, 3)
        r = self.client.get(reverse("submission_detail", args=[sub.pk]))
        self.assertContains(r, 'aria-label="Вещества — верно"', count=3)
        self.assertContains(r, 'aria-label="Коэффициенты — ошибка"', count=1)
        r = s.get(reverse("student_assignment", args=[a.pk]))
        self.assertContains(r, 'class="answer-checks"', count=2)
        self.assertNotContains(r, 'aria-label="Коэффициенты — ошибка"')

        self.client.post(reverse("submission_detail", args=[sub.pk]),
                         {"action": "appeal", "appeal": ap.pk, "decision": "reject", "response": "уже учтено", "score": ""})
        ap.refresh_from_db()
        self.assertEqual(ap.status, Appeal.REJECTED)

    def test_answer_badges_wrong_elements_invalid_and_empty(self):
        a = self.make_assignment(is_published=True)
        invalid, _, swapped = a.items.all()
        student = self.student_client()
        url = reverse("student_assignment", args=[a.pk])
        post = {
            "action": "submit",
            f"a_{invalid.pk}_L_0_f": "Cu", f"a_{invalid.pk}_R_0_f": "<script>1</script>",
            f"a_{swapped.pk}_L_0_f": "NaOH", f"a_{swapped.pk}_L_1_f": "HCl",
            f"a_{swapped.pk}_R_0_f": "KCl", f"a_{swapped.pk}_R_1_f": "H2O",
        }
        student.post(url, post)
        page = student.get(url)
        self.assertContains(page, 'class="answer-checks"', count=2)
        self.assertContains(page, "Ответ не дан.")
        self.assertContains(page, 'aria-label="Элементы — не удалось проверить"')
        self.assertContains(page, 'aria-label="Элементы — ошибка"')
        self.assertContains(page, "Только слева — Na.")
        self.assertContains(page, "Только справа — K.")
        self.assertNotContains(page, "<script>1</script>")
        self.assertNotContains(page, "NaCl")
        self.assertNotContains(page, "HNO")

    def test_add_student_answer_as_alternative(self):
        self.import_text("2H2O2 = 2H2O + O2")
        a = Assignment.objects.create(title="Т", is_published=True, show_reactants=True, show_products=False)
        a.groups.add(self.group)
        item = AssignmentItem.objects.create(assignment=a, reaction=Reaction.objects.get())
        s = self.student_client(2)
        s.post(reverse("student_assignment", args=[a.pk]), {
            "action": "submit",
            f"a_{item.pk}_L_0_c": "1", f"a_{item.pk}_L_0_f": "H2O2", f"a_{item.pk}_L_0_t": "fixed",
            f"a_{item.pk}_R_0_c": "1", f"a_{item.pk}_R_0_f": "H2", f"a_{item.pk}_R_0_t": "extra",
            f"a_{item.pk}_R_1_c": "1", f"a_{item.pk}_R_1_f": "O2", f"a_{item.pk}_R_1_t": "extra",
        })
        ans = Answer.objects.get()
        self.assertEqual(ans.verdict, "wrong")
        self.client.post(reverse("submission_detail", args=[ans.submission_id]),
                         {"action": "add_alternative", "answer": ans.pk})
        ans.refresh_from_db()
        self.assertEqual(ans.verdict, "correct")
        self.assertEqual(Reaction.objects.count(), 2)

    def test_deadline_and_date_results(self):
        a = self.make_assignment(is_published=True, due_at=timezone.now() - timedelta(hours=1),
                                 results_mode=Assignment.RESULTS_DATE,
                                 results_date=timezone.now() + timedelta(days=1))
        s = self.student_client()
        s.post(reverse("student_assignment", args=[a.pk]), {"action": "submit"})
        self.assertFalse(Submission.objects.filter(status=Submission.SUBMITTED).exists())
        a.allow_late = True
        a.save()
        s.post(reverse("student_assignment", args=[a.pk]), {"action": "submit"})
        sub = Submission.objects.get()
        self.assertTrue(sub.is_late)
        self.assertFalse(sub.results_visible())
        a.results_date = timezone.now() - timedelta(minutes=1)
        a.save()
        sub.refresh_from_db()
        self.assertTrue(sub.results_visible())

    def test_pages_render(self):
        a = self.make_assignment()
        for name, args in [("teacher_dashboard", []), ("group_list", []), ("group_detail", [self.group.pk]),
                           ("reaction_list", []), ("reaction_import", []), ("reaction_new", []),
                           ("reaction_edit", [Reaction.objects.first().pk]), ("assignment_list", []),
                           ("assignment_new", []), ("assignment_detail", [a.pk]), ("assignment_edit", [a.pk]),
                           ("assignment_add", [a.pk]), ("assignment_check", [a.pk]), ("assignment_preview", [a.pk]),
                           ("assignment_results", [a.pk]), ("appeal_list", []), ("tag_list", [])]:
            r = self.client.get(reverse(name, args=args))
            self.assertEqual(r.status_code, 200, name)
        r = self.client.get(reverse("assignment_results", args=[a.pk]) + "?format=csv")
        self.assertEqual(r.status_code, 200)

    def test_builder_save(self):
        a = self.make_assignment()
        item = a.items.first()
        self.client.post(reverse("assignment_detail", args=[a.pk]), {
            f"show_products_{item.pk}": "1", f"hide_water_{item.pk}": "0", f"ov_{item.pk}_R:NO2": "0"})
        item.refresh_from_db()
        self.assertEqual((item.show_products, item.hide_water, item.show_count), (True, False, None))
        self.assertEqual(item.overrides, {"R:NO2": False})
        v = item_view(item)
        self.assertEqual(v.hidden_count("R"), 1)

    def test_teacher_sets_password(self):
        st = self.group.students.get(user__username="petrova.m")
        url = reverse("student_action", args=[st.pk])
        self.client.post(url, {"action": "set_password", "password": "123"})
        self.assertTrue(st.user.check_password(self.creds[2]["password"]))  # слишком короткий — не изменён
        self.client.post(url, {"action": "set_password", "password": "himiya-2026"})
        st.user.refresh_from_db()
        self.assertTrue(st.user.check_password("himiya-2026"))

    def test_single_water_notice(self):
        a = self.make_assignment(is_published=True)
        s = self.student_client()
        r = s.get(reverse("student_assignment", args=[a.pk]))
        self.assertEqual(r.context["water_mode"], "")
        item = a.items.first()
        item.hide_water = True
        item.save()
        r = s.get(reverse("student_assignment", args=[a.pk]))
        self.assertEqual(r.context["water_mode"], "some")
        self.assertContains(r, "вода не показана", count=1)
        a.hide_water = True
        a.save()
        r = s.get(reverse("student_assignment", args=[a.pk]))
        self.assertEqual(r.context["water_mode"], "all")

    def test_tags(self):
        Tag.objects.create(name="ОВР")
        ovr = Tag.objects.get()
        text = "Al + O2 = Al2O3"
        self.client.post(reverse("reaction_import"), {"text": text, "step": "save", "include_1": "1",
                                                      "choice_1": "opt0", "tags": [ovr.pk], "new_tags": "9 класс, овр"})
        r = Reaction.objects.get()
        self.assertEqual(sorted(t.name for t in r.tags.all()), ["9 класс", "ОВР"])
        self.assertEqual(Tag.objects.count(), 2)
        # поиск без учёта регистра работает и для кириллицы
        resp = self.client.get(reverse("reaction_list") + "?q=овр")
        self.assertEqual(resp.context["total"], 1)
        self.assertEqual(Tag.objects.filter(name__iexact="овр").count(), 1)
        self.assertEqual([t.name for t in Tag.objects.all()], ["9 класс", "ОВР"])
        # фильтр по тэгу
        resp = self.client.get(reverse("reaction_list") + f"?tag={ovr.pk}")
        self.assertEqual(resp.context["total"], 1)
        resp = self.client.get(reverse("reaction_list") + "?tag=-")
        self.assertEqual(resp.context["total"], 0)
        # правка реакции: снять тэг, добавить новый
        self.client.post(reverse("reaction_edit", args=[r.pk]),
                         {"text": r.text(), "comment": "", "tags": [ovr.pk], "new_tags": "оксиды"})
        self.assertEqual(sorted(t.name for t in r.tags.all()), ["ОВР", "оксиды"])
        # переименование в существующее имя объединяет тэги
        ox = Tag.objects.get(name="оксиды")
        self.client.post(reverse("tag_list"), {"action": "rename", "tag": ox.pk, "name": "овр"})
        self.assertEqual([t.name for t in r.tags.all()], ["ОВР"])
        self.client.post(reverse("tag_list"), {"action": "delete", "tag": ovr.pk})
        self.assertEqual(r.tags.count(), 0)
        self.assertEqual(Reaction.objects.count(), 1)

    def test_live_preview(self):
        r = self.client.get(reverse("reaction_live_preview"), {"text": "Zn + HCl →_(HCl_((aq.))) ZnCl2 + H2"})
        self.assertContains(r, "<sub>(aq.)</sub>")
        self.assertContains(r, "Коэффициенты не указаны")
        r = self.client.get(reverse("reaction_live_preview"), {"text": "H2 + O2"})
        self.assertContains(r, "стрелка")

    def test_builder_preview_saves_first(self):
        a = self.make_assignment()
        item = a.items.first()
        r = self.client.post(reverse("assignment_detail", args=[a.pk]),
                             {f"show_reactants_{item.pk}": "", f"show_products_{item.pk}": "1", "action": "preview"})
        self.assertEqual(r["Location"], reverse("assignment_preview", args=[a.pk]))
        item.refresh_from_db()
        self.assertTrue(item.show_products)
        # перемещение пункта тоже сохраняет несохранённые настройки
        second = a.items.all()[1]
        self.client.post(reverse("item_action", args=[a.pk, second.pk]),
                         {"action": "up", f"show_reactants_{second.pk}": "0"})
        second.refresh_from_db()
        self.assertEqual((second.position, second.show_reactants), (0, False))

    def test_student_cannot_see_teacher_pages(self):
        s = self.student_client()
        r = s.get(reverse("assignment_list"))
        self.assertEqual(r.status_code, 302)
