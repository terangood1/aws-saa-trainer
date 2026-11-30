from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from .admin import QuestionAdmin
from .models import Choice, Question, QuestionVerification


class QuestionModelTests(TestCase):
    def test_new_question_defaults_to_unpublished(self):
        question = Question.objects.create(text='신규 문제')
        question.refresh_from_db()
        self.assertIs(question.is_published, False)

    def test_create_question_with_default_single_type(self):
        question = Question.objects.create(
            text='객체 저장에 사용하는 AWS 서비스는 무엇인가요?',
            explanation='Amazon S3는 객체 스토리지 서비스입니다.',
        )
        question.refresh_from_db()

        self.assertEqual(question.text, '객체 저장에 사용하는 AWS 서비스는 무엇인가요?')
        self.assertEqual(question.question_type, Question.QuestionType.SINGLE)
        self.assertEqual(str(question), '객체 저장에 사용하는 AWS 서비스는 무엇인가요?')

    def test_create_multiple_answer_question(self):
        question = Question.objects.create(
            text='스토리지 서비스를 모두 선택하세요.',
            explanation='Amazon S3와 Amazon EBS는 스토리지 서비스입니다.',
            question_type=Question.QuestionType.MULTIPLE,
        )
        question.refresh_from_db()

        self.assertEqual(question.question_type, Question.QuestionType.MULTIPLE)


class ChoiceModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.question = Question.objects.create(
            text='객체 저장에 사용하는 AWS 서비스는 무엇인가요?',
            explanation='Amazon S3는 객체 스토리지 서비스입니다.',
        )

    def test_question_reverse_relation_returns_four_choices(self):
        choices = [
            Choice.objects.create(
                question=self.question,
                text=text,
                is_correct=(position == 1),
                position=position,
            )
            for position, text in enumerate(
                ['Amazon S3', 'Amazon EC2', 'Amazon RDS', 'Amazon Route 53'],
                start=1,
            )
        ]

        self.assertCountEqual(self.question.choices.all(), choices)
        self.assertEqual(self.question.choices.count(), 4)

    def test_duplicate_position_for_same_question_raises_integrity_error(self):
        Choice.objects.create(question=self.question, text='Amazon S3', position=1)

        # 안쪽 트랜잭션을 롤백하여 TestCase의 트랜잭션을 정상 상태로 유지한다.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Choice.objects.create(
                    question=self.question, text='Amazon EC2', position=1,
                )

        self.assertEqual(self.question.choices.count(), 1)

    def test_same_position_is_allowed_for_different_questions(self):
        other_question = Question.objects.create(
            text='가상 서버를 제공하는 AWS 서비스는 무엇인가요?',
            explanation='Amazon EC2는 가상 서버를 제공합니다.',
        )
        Choice.objects.create(question=self.question, text='Amazon S3', position=1)
        other_choice = Choice.objects.create(
            question=other_question, text='Amazon EC2', position=1,
        )

        self.assertEqual(other_question.choices.get(), other_choice)

    def test_position_outside_one_to_five_fails_full_clean(self):
        for position in (0, 6):
            with self.subTest(position=position):
                choice = Choice(question=self.question, text='예시 선택지', position=position)

                with self.assertRaises(ValidationError) as error:
                    choice.full_clean()

                self.assertIn('position', error.exception.message_dict)

    def test_positions_one_to_five_pass_full_clean(self):
        for position in range(1, 6):
            with self.subTest(position=position):
                choice = Choice(question=self.question, text='예시 선택지', position=position)
                choice.full_clean()


class QuestionAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = get_user_model().objects.create_superuser(username='admin')
        cls.user = get_user_model().objects.create_user(username='user')
        cls.staff = get_user_model().objects.create_user(username='staff', is_staff=True)

    def setUp(self):
        self.client.force_login(self.superuser)
        self.add_url = reverse('admin:questions_question_add')
        self.list_url = reverse('admin:questions_question_changelist')

    def payload(self, count=4, correct=(1,), question_type='SINGLE', positions=None):
        data = {
            'text': 'AWS 서비스 문제', 'explanation': '서비스 해설',
            'question_type': question_type,
            'choices-TOTAL_FORMS': str(count), 'choices-INITIAL_FORMS': '0',
            'choices-MIN_NUM_FORMS': '0', 'choices-MAX_NUM_FORMS': '10',
            '_save': 'Save',
        }
        for index in range(count):
            data[f'choices-{index}-text'] = f'선택지 {index + 1}'
            if positions is not None:
                data[f'choices-{index}-position'] = positions[index]
            if index + 1 in correct:
                data[f'choices-{index}-is_correct'] = 'on'
        return data

    def assert_rejected(self, data, message):
        response = self.client.post(self.add_url, data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, message)
        self.assertFalse(Question.objects.exists())
        self.assertFalse(Choice.objects.exists())

    def test_question_is_registered(self):
        self.assertIsInstance(admin.site._registry[Question], QuestionAdmin)

    def test_admin_access_permissions(self):
        self.client.logout()
        response = self.client.get(self.list_url)
        self.assertRedirects(response, f"{reverse('admin:login')}?next={self.list_url}")
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.list_url).status_code, 302)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.list_url).status_code, 403)
        self.client.force_login(self.superuser)
        self.assertEqual(self.client.get(self.list_url).status_code, 200)

    def test_search_by_question_text(self):
        match = Question.objects.create(text='Amazon S3 storage', explanation='S3')
        Question.objects.create(text='Amazon EC2 compute', explanation='EC2')
        response = self.client.get(self.list_url, {'q': 'S3'})
        self.assertEqual(list(response.context['cl'].queryset), [match])

    def test_filter_and_latest_first_ordering(self):
        older = Question.objects.create(text='older', explanation='test')
        newer = Question.objects.create(text='newer', explanation='test', question_type='MULTIPLE')
        response = self.client.get(self.list_url)
        self.assertEqual(list(response.context['cl'].queryset), [newer, older])
        response = self.client.get(self.list_url, {'question_type__exact': 'MULTIPLE'})
        self.assertEqual(list(response.context['cl'].queryset), [newer])

    def test_add_page_has_four_blank_choices(self):
        response = self.client.get(self.add_url)
        self.assertEqual(len(response.context['inline_admin_formsets'][0].formset.forms), 4)

    def test_question_type_is_editable_only_on_add_page(self):
        response = self.client.get(self.add_url)
        self.assertIn('question_type', response.context['adminform'].form.fields)
        self.assertContains(response, '<select name="question_type"')
        for question_type in ('SINGLE', 'MULTIPLE'):
            with self.subTest(question_type=question_type):
                Question.objects.all().delete()
                question, _ = self.saved_question_payload(question_type)
                response = self.client.get(reverse('admin:questions_question_change', args=[question.pk]))
                self.assertNotIn('question_type', response.context['adminform'].form.fields)
                self.assertIn('question_type', response.context['adminform'].readonly_fields)
                self.assertNotContains(response, 'name="question_type"')
                self.assertContains(response, question.get_question_type_display())

    def test_edit_other_fields_without_posting_question_type(self):
        question, data = self.saved_question_payload()
        del data['question_type']
        data.update({'text': '수정 본문', 'explanation': '수정 해설',
                     'choices-0-text': '수정 선택지', 'choices-1-is_correct': 'on'})
        del data['choices-0-is_correct']
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertRedirects(response, self.list_url)
        question.refresh_from_db()
        self.assertEqual(question.question_type, 'SINGLE')
        self.assertEqual(question.text, '수정 본문')
        self.assertEqual(question.explanation, '수정 해설')
        self.assertEqual(question.choices.get(position=1).text, '수정 선택지')
        self.assertEqual(question.choices.get(is_correct=True).position, 2)

    def test_invalid_posted_type_is_ignored(self):
        question, data = self.saved_question_payload('MULTIPLE')
        data['question_type'] = 'INVALID'
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertRedirects(response, self.list_url)
        question.refresh_from_db()
        self.assertEqual(question.question_type, 'MULTIPLE')

    def test_change_page_has_no_extra_blank_choices(self):
        for question_type, count in (('SINGLE', 4), ('MULTIPLE', 5)):
            with self.subTest(question_type=question_type):
                # 각 유형의 실제 수정 화면을 독립적으로 확인한다.
                Question.objects.all().delete()
                question, _ = self.saved_question_payload(question_type)
                response = self.client.get(reverse('admin:questions_question_change', args=[question.pk]))
                inline = response.context['inline_admin_formsets'][0]
                self.assertEqual(len(inline.formset.forms), count)
                self.assertEqual(len(inline.formset.extra_forms), 0)
                self.assertEqual(
                    [form.instance.pk for form in inline.formset.forms],
                    list(question.choices.order_by('position').values_list('pk', flat=True)),
                )

    def test_change_page_keeps_default_add_support(self):
        question, _ = self.saved_question_payload()
        response = self.client.get(reverse('admin:questions_question_change', args=[question.pk]))
        inline = response.context['inline_admin_formsets'][0]
        self.assertTrue(inline.has_add_permission)
        self.assertGreater(inline.formset.max_num, inline.formset.total_form_count())
        self.assertContains(response, 'id="choices-empty"')
        self.assertContains(response, 'name="choices-__prefix__-text"')
        self.assertContains(response, 'admin/js/inlines.js')

    def test_save_valid_single_question(self):
        response = self.client.post(self.add_url, self.payload())
        self.assertRedirects(response, self.list_url)
        question = Question.objects.get()
        self.assertEqual(question.choices.count(), 4)
        self.assertEqual(question.choices.filter(is_correct=True).count(), 1)
        self.assertEqual(question.explanation, '서비스 해설')
        self.assertEqual(list(question.choices.order_by('position').values_list('position', flat=True)), [1, 2, 3, 4])

    def test_reject_fewer_or_more_than_four_choices(self):
        for count in (0, 3, 5):
            with self.subTest(count=count):
                self.assert_rejected(
                    self.payload(count=count, positions=[1, 2, 3, 4, 1][:count]),
                    'SINGLE 유형의 선택지는 정확히 4개여야 합니다.',
                )

    def test_single_requires_exactly_one_correct_answer(self):
        for correct in ((), (1, 2), (1, 2, 3, 4)):
            with self.subTest(correct=correct):
                self.assert_rejected(self.payload(correct=correct), 'SINGLE 유형은 정답이 정확히 1개여야 합니다.')

    def test_multiple_requires_at_least_two_correct_answers(self):
        for correct in ((), (1,)):
            with self.subTest(correct=correct):
                self.assert_rejected(
                    self.payload(count=5, correct=correct, question_type='MULTIPLE'),
                    'MULTIPLE 유형은 정답이 2개 이상이어야 합니다.',
                )

    def test_save_valid_multiple_question(self):
        for count in (2, 3, 4, 5):
            with self.subTest(count=count):
                response = self.client.post(self.add_url, self.payload(
                    count=5, correct=tuple(range(1, count + 1)), question_type='MULTIPLE',
                ))
                self.assertRedirects(response, self.list_url)
                self.assertEqual(Question.objects.latest('pk').choices.filter(is_correct=True).count(), count)
                self.assertEqual(list(Question.objects.latest('pk').choices.order_by('position').values_list('position', flat=True)), [1, 2, 3, 4, 5])

    def test_submitted_duplicate_positions_are_ignored(self):
        response = self.client.post(self.add_url, self.payload(positions=[1, 1, 3, 4]))
        self.assertRedirects(response, self.list_url)
        self.assertEqual(list(Choice.objects.order_by('position').values_list('position', flat=True)), [1, 2, 3, 4])

    def test_submitted_invalid_positions_are_ignored(self):
        response = self.client.post(self.add_url, self.payload(positions=[0, 5, 'invalid', -1]))
        self.assertRedirects(response, self.list_url)
        self.assertEqual(list(Choice.objects.order_by('position').values_list('position', flat=True)), [1, 2, 3, 4])

    def saved_question_payload(self, question_type='SINGLE'):
        count = 5 if question_type == 'MULTIPLE' else 4
        correct = (1, 2) if question_type == 'MULTIPLE' else (1,)
        self.client.post(self.add_url, self.payload(count=count, correct=correct, question_type=question_type))
        question = Question.objects.get()
        data = self.payload(count=count, correct=correct, question_type=question_type)
        data['choices-INITIAL_FORMS'] = str(count)
        for index, choice in enumerate(question.choices.order_by('position')):
            data[f'choices-{index}-id'] = str(choice.pk)
        return question, data

    def test_edit_question_and_inline(self):
        question, data = self.saved_question_payload()
        data['text'] = '수정한 문제'
        data['explanation'] = '수정한 해설'
        data['choices-0-text'] = '수정한 선택지'
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertRedirects(response, self.list_url)
        question.refresh_from_db()
        self.assertEqual(question.text, '수정한 문제')
        self.assertEqual(question.explanation, '수정한 해설')
        self.assertEqual(question.choices.get(position=1).text, '수정한 선택지')

    def test_posted_type_change_is_ignored(self):
        question, data = self.saved_question_payload()
        data['question_type'] = 'MULTIPLE'
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertRedirects(response, self.list_url)
        question.refresh_from_db()
        self.assertEqual(question.question_type, 'SINGLE')

    def test_deleting_choice_is_rejected(self):
        question, data = self.saved_question_payload()
        data['choices-3-DELETE'] = 'on'
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertContains(response, 'SINGLE 유형의 선택지는 정확히 4개여야 합니다.')
        self.assertEqual(question.choices.count(), 4)

    def test_position_is_not_an_editable_form_field(self):
        response = self.client.get(self.add_url)
        formset = response.context['inline_admin_formsets'][0].formset
        self.assertNotIn('position', formset.forms[0].fields)
        self.assertNotContains(response, 'name="choices-0-position"')

    def test_existing_positions_cannot_be_swapped_by_post(self):
        question, data = self.saved_question_payload()
        before = dict(question.choices.values_list('pk', 'position'))
        for index, position in enumerate([2, 1, 4, 3]):
            data[f'choices-{index}-position'] = position
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertRedirects(response, self.list_url)
        self.assertEqual(dict(question.choices.values_list('pk', 'position')), before)

    def replacement_payload(self, indexes):
        question, data = self.saved_question_payload()
        before = dict(question.choices.values_list('pk', 'position'))
        data['choices-TOTAL_FORMS'] = str(4 + len(indexes))
        for offset, index in enumerate(indexes, start=4):
            data[f'choices-{index}-DELETE'] = 'on'
            data[f'choices-{offset}-text'] = f'교체 선택지 {offset}'
            if index == 0:
                data[f'choices-{offset}-is_correct'] = 'on'
        return question, data, before

    def test_deleted_positions_are_reused_by_new_choices(self):
        question, data, before = self.replacement_payload([0, 2])
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertRedirects(response, self.list_url)
        self.assertEqual(list(question.choices.order_by('position').values_list('position', flat=True)), [1, 2, 3, 4])
        self.assertEqual(list(question.choices.filter(text__startswith='교체').order_by('position').values_list('position', flat=True)), [1, 3])
        for pk, position in before.items():
            if position in (2, 4):
                self.assertEqual(question.choices.get(pk=pk).position, position)

    def test_replace_all_four_choices(self):
        question, data, before = self.replacement_payload([0, 1, 2, 3])
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertRedirects(response, self.list_url)
        self.assertFalse(question.choices.filter(pk__in=before).exists())
        self.assertEqual(list(question.choices.order_by('position').values_list('position', flat=True)), [1, 2, 3, 4])

    def test_invalid_replacement_does_not_delete_existing_choices(self):
        question, data, before = self.replacement_payload([0])
        data.pop('choices-4-is_correct')
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertContains(response, 'SINGLE 유형은 정답이 정확히 1개여야 합니다.')
        self.assertEqual(dict(question.choices.values_list('pk', 'position')), before)

    def test_duplicate_existing_choice_ids_are_rejected(self):
        question, data = self.saved_question_payload()
        data['choices-1-id'] = data['choices-0-id']
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertContains(response, '선택지 정보가 변경되었거나 올바르지 않습니다.')
        self.assertEqual(question.choices.count(), 4)

    def test_missing_management_data_returns_form_error(self):
        data = self.payload()
        del data['choices-TOTAL_FORMS']
        response = self.client.post(self.add_url, data)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Question.objects.exists())

    def test_multiple_rejects_incorrect_choice_counts(self):
        for count in (0, 4, 6):
            with self.subTest(count=count):
                self.assert_rejected(
                    self.payload(count=count, correct=(1, 2), question_type='MULTIPLE'),
                    'MULTIPLE 유형의 선택지는 정확히 5개여야 합니다.',
                )

    def test_posted_type_cannot_change_required_choice_count(self):
        question, data = self.saved_question_payload()
        before = dict(question.choices.values_list('pk', 'position'))
        data.update({'question_type': 'MULTIPLE', 'choices-TOTAL_FORMS': '5',
                     'choices-4-text': '다섯 번째 선택지', 'choices-4-is_correct': 'on'})
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertContains(response, 'SINGLE 유형의 선택지는 정확히 4개여야 합니다.')
        question.refresh_from_db()
        self.assertEqual(question.question_type, 'SINGLE')
        self.assertEqual(question.choices.count(), 4)
        self.assertEqual(dict(question.choices.filter(pk__in=before).values_list('pk', 'position')), before)

    def test_posted_type_cannot_relax_single_answer_validation(self):
        question, data = self.saved_question_payload()
        data.update({'question_type': 'MULTIPLE', 'choices-1-is_correct': 'on'})
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertContains(response, 'SINGLE 유형은 정답이 정확히 1개여야 합니다.')
        question.refresh_from_db()
        self.assertEqual(question.question_type, 'SINGLE')
        self.assertEqual(question.choices.count(), 4)

    def test_posted_single_type_is_ignored_for_multiple(self):
        question, data = self.saved_question_payload('MULTIPLE')
        url = reverse('admin:questions_question_change', args=[question.pk])
        data['question_type'] = 'SINGLE'
        response = self.client.post(url, data)
        self.assertRedirects(response, self.list_url)
        question.refresh_from_db()
        self.assertEqual(question.question_type, 'MULTIPLE')
        self.assertEqual(question.choices.count(), 5)
        del data['choices-1-is_correct']
        response = self.client.post(url, data)
        self.assertContains(response, 'MULTIPLE 유형은 정답이 2개 이상이어야 합니다.')
        question.refresh_from_db()
        self.assertEqual(question.question_type, 'MULTIPLE')
        self.assertEqual(list(question.choices.order_by('position').values_list('position', flat=True)), [1, 2, 3, 4, 5])

    def test_posted_type_cannot_relax_multiple_choice_count(self):
        question, data = self.saved_question_payload('MULTIPLE')
        before = dict(question.choices.values_list('pk', 'position'))
        data.update({'question_type': 'SINGLE', 'choices-1-DELETE': 'on'})
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertContains(response, 'MULTIPLE 유형의 선택지는 정확히 5개여야 합니다.')
        self.assertEqual(dict(question.choices.values_list('pk', 'position')), before)

    def test_replace_multiple_choices_reuses_deleted_positions(self):
        question, data = self.saved_question_payload('MULTIPLE')
        before = dict(question.choices.values_list('pk', 'position'))
        data.update({'choices-TOTAL_FORMS': '7', 'choices-0-DELETE': 'on',
                     'choices-4-DELETE': 'on', 'choices-5-text': '교체 정답',
                     'choices-5-is_correct': 'on', 'choices-6-text': '교체 오답'})
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertRedirects(response, self.list_url)
        self.assertEqual(question.choices.get(position=1).text, '교체 정답')
        self.assertEqual(question.choices.get(position=5).text, '교체 오답')
        self.assertEqual(question.choices.count(), 5)
        for pk, position in before.items():
            if position in (2, 3, 4):
                self.assertEqual(question.choices.get(pk=pk).position, position)

    def test_replace_all_five_multiple_choices(self):
        question, data = self.saved_question_payload('MULTIPLE')
        data['choices-TOTAL_FORMS'] = '10'
        for index in range(5):
            data[f'choices-{index}-DELETE'] = 'on'
            data[f'choices-{index + 5}-text'] = f'새 선택지 {index}'
            if index < 2:
                data[f'choices-{index + 5}-is_correct'] = 'on'
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertRedirects(response, self.list_url)
        self.assertEqual(list(question.choices.order_by('position').values_list('position', flat=True)), [1, 2, 3, 4, 5])

    def test_legacy_multiple_with_four_choices_is_preserved_until_fixed(self):
        question, data = self.saved_question_payload()
        Question.objects.filter(pk=question.pk).update(question_type='MULTIPLE')
        data['question_type'] = 'MULTIPLE'
        data['choices-1-is_correct'] = 'on'
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertContains(response, 'MULTIPLE 유형의 선택지는 정확히 5개여야 합니다.')
        self.assertEqual(question.choices.count(), 4)
        data.update({'choices-TOTAL_FORMS': '5', 'choices-4-text': '추가 선택지'})
        response = self.client.post(reverse('admin:questions_question_change', args=[question.pk]), data)
        self.assertRedirects(response, self.list_url)
        self.assertEqual(question.choices.count(), 5)


class QuestionListTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.single = Question.objects.create(
            text='EC2 인스턴스의 가용성을 높이는 방법은 무엇입니까?',
            explanation='목록에 표시되면 안 되는 해설',
            is_published=True,
        )
        cls.multiple = Question.objects.create(
            text='S3 데이터 보호를 위해 사용할 수 있는 기능을 고르세요.',
            question_type=Question.QuestionType.MULTIPLE,
            is_published=True,
        )
        Choice.objects.create(
            question=cls.single,
            text='목록에 표시되면 안 되는 정답 선택지',
            is_correct=True,
            position=1,
        )

    def test_public_list_url(self):
        self.assertEqual(reverse('questions:list'), '/questions/')
        response = self.client.get('/questions/')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'questions/question_list.html')

    def test_saved_question_text_and_date_are_displayed(self):
        response = self.client.get(reverse('questions:list'))
        self.assertContains(response, self.single.text)
        self.assertContains(response, self.multiple.text)
        created = timezone.localtime(self.single.created_at)
        self.assertContains(response, f'{created.year}년 {created.month}월 {created.day}일')

    def test_list_excludes_unpublished_questions(self):
        hidden = Question.objects.create(text='비공개 문제 본문')
        response = self.client.get(reverse('questions:list'))
        self.assertContains(response, self.single.text)
        self.assertNotContains(response, hidden.text)

    def test_questions_are_displayed_newest_first(self):
        Question.objects.filter(pk=self.multiple.pk).update(
            created_at=self.single.created_at - timedelta(days=1),
        )
        response = self.client.get(reverse('questions:list'))
        self.assertContains(response, self.single.text)
        self.assertContains(response, self.multiple.text)
        self.assertLess(
            response.content.index(self.single.text.encode()),
            response.content.index(self.multiple.text.encode()),
        )

    def test_question_types_are_displayed_in_korean(self):
        response = self.client.get(reverse('questions:list'))
        self.assertContains(response, '단일 정답')
        self.assertContains(response, '복수 정답')

    def test_empty_list_displays_message(self):
        Question.objects.all().delete()
        response = self.client.get(reverse('questions:list'))
        self.assertContains(response, '등록된 문제가 없습니다.')

    def test_answers_and_explanations_are_not_exposed(self):
        response = self.client.get(reverse('questions:list'))
        self.assertNotContains(response, self.single.explanation)
        self.assertNotContains(response, self.single.choices.get().text)
        self.assertNotContains(response, 'is_correct')


class QuestionDetailTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.single = Question.objects.create(
            text='단일 문제 본문', explanation='비공개 단일 해설', is_published=True,
        )
        cls.multiple = Question.objects.create(
            text='복수 문제 본문',
            explanation='비공개 복수 해설',
            question_type=Question.QuestionType.MULTIPLE,
            is_published=True,
        )
        Question.objects.filter(pk=cls.multiple.pk).update(created_at=cls.single.created_at)
        for question, positions, correct_count in (
            (cls.single, (4, 2, 1, 3), 1),
            (cls.multiple, (5, 3, 2, 1, 4), 2),
        ):
            for position in positions:
                Choice.objects.create(
                    question=question, position=position,
                    text=f'{question.text} 선택지 {position}', is_correct=position <= correct_count,
                )
        cls.single_url = reverse('questions:detail', args=[cls.single.pk])
        cls.multiple_url = reverse('questions:detail', args=[cls.multiple.pk])

    def test_detail_shows_only_requested_question_and_progress(self):
        self.assertEqual(self.single_url, f'/questions/{self.single.pk}/')
        response = self.client.get(self.single_url)
        self.assertTemplateUsed(response, 'questions/question_detail.html')
        self.assertContains(response, f'<h1 id="question-text" class="h5 question-text fw-bold mb-3">{self.single.text}</h1>', html=True)
        self.assertNotContains(response, self.multiple.text)
        self.assertContains(response, '2 / 2')
        self.assertContains(self.client.get(self.multiple_url), '1 / 2')

    def test_unknown_question_returns_404(self):
        self.assertEqual(self.client.get('/questions/999999/').status_code, 404)

    def test_unpublished_question_returns_404_for_get_and_post(self):
        Question.objects.filter(pk=self.single.pk).update(is_published=False)
        correct = self.single.choices.get(position=1)
        self.assertEqual(self.client.get(self.single_url).status_code, 404)
        self.assertEqual(self.client.post(self.single_url, {'answers': [correct.pk]}).status_code, 404)

    def test_progress_and_next_question_exclude_unpublished_questions(self):
        hidden = Question.objects.create(text='공개 문제 사이에 있는 비공개 문제')
        older = Question.objects.create(text='다음 공개 문제', is_published=True)
        Question.objects.filter(pk=hidden.pk).update(created_at=self.single.created_at - timedelta(days=1))
        Question.objects.filter(pk=older.pk).update(created_at=self.single.created_at - timedelta(days=2))

        older_url = reverse('questions:detail', args=[older.pk])
        self.assertContains(self.client.get(older_url), '3 / 3')
        correct = self.single.choices.get(position=1)
        response = self.client.post(self.single_url, {'answers': [correct.pk]})
        self.assertEqual(response.context['next_question_id'], older.pk)
        self.assertContains(response, f'href="{older_url}"')

    def test_result_preserves_explanation_line_breaks(self):
        Question.objects.filter(pk=self.single.pk).update(explanation='정답 해설\n\n오답 분석\n<선택지>')
        correct = self.single.choices.get(position=1)
        response = self.client.post(self.single_url, {'answers': [correct.pk]})
        self.assertContains(response, '정답 해설<br><br>오답 분석<br>&lt;선택지&gt;')

    def test_single_renders_four_radios_in_position_order(self):
        response = self.client.get(self.single_url)
        self.assertContains(response, 'type="radio"', count=4)
        self.assertContains(response, '(1개 선택)')
        self.assertNotContains(response, 'type="checkbox"')
        ordered = list(self.single.choices.order_by('position').values_list('text', flat=True))
        html = response.content.decode()
        self.assertEqual(sorted(ordered, key=html.index), ordered)

    def test_multiple_renders_five_checkboxes_and_uses_current_correct_count(self):
        for correct_count in (2, 3):
            with self.subTest(correct_count=correct_count):
                self.multiple.choices.filter(position=3).update(is_correct=correct_count == 3)
                response = self.client.get(self.multiple_url)
                self.assertContains(response, 'type="checkbox"', count=5)
                self.assertNotContains(response, 'type="radio"')
                self.assertContains(response, f'({correct_count}개 선택)')

    def test_detail_omits_type_badges_explanations_and_correctness(self):
        for url, question in ((self.single_url, self.single), (self.multiple_url, self.multiple)):
            response = self.client.get(url)
            for hidden in (question.explanation, 'is_correct', 'SINGLE', 'MULTIPLE', 'badge', 'checked'):
                self.assertNotContains(response, hidden)
            self.assertEqual(
                response.context['choices'],
                list(question.choices.order_by('position').values('id', 'text')),
            )
            self.assertNotIn('question', response.context)

    def test_list_cards_link_to_the_detail_pages(self):
        response = self.client.get(reverse('questions:list'))
        for url in (self.single_url, self.multiple_url):
            self.assertContains(response, f'href="{url}"')
        self.assertContains(response, 'stretched-link', count=2)

    def test_responsive_structure_and_same_page_submission(self):
        response = self.client.get(self.single_url)
        self.assertContains(response, 'name="viewport"')
        self.assertContains(response, 'p-3 p-sm-4')
        self.assertContains(response, 'd-flex flex-wrap')
        self.assertContains(response, 'questions/quiz.css')
        self.assertContains(response, 'questions/quiz.js')
        self.assertContains(response, '<form id="quiz-form" method="post" data-required-count="1">')
        self.assertContains(response, 'type="submit" disabled')

    def test_invalid_submissions_are_rejected(self):
        first, second, third = self.multiple.choices.order_by('position')[:3]
        foreign = self.single.choices.get(position=1)
        for url, answers in (
            (self.single_url, []),
            (self.single_url, [first.pk, foreign.pk]),
            (self.multiple_url, [first.pk]),
            (self.multiple_url, [first.pk, first.pk]),
            (self.multiple_url, [first.pk, foreign.pk]),
            (self.multiple_url, [first.pk, 'invalid']),
            (self.multiple_url, [first.pk, second.pk, third.pk]),
        ):
            with self.subTest(url=url, answers=answers):
                response = self.client.post(url, {'answers': answers})
                self.assertContains(response, 'role="alert"', status_code=400)
                self.assertTemplateUsed(response, 'questions/question_detail.html')
                self.assertTemplateNotUsed(response, 'questions/question_result.html')
                self.assertNotContains(response, '실제 정답', status_code=400)
                self.assertNotContains(response, self.multiple.explanation, status_code=400)

    def test_post_requires_csrf_token(self):
        self.client.handler.enforce_csrf_checks = True
        choices = list(self.multiple.choices.order_by('-position').values_list('pk', flat=True)[:2])
        self.assertEqual(self.client.post(self.multiple_url, {'answers': choices}).status_code, 403)
        token = self.client.get(self.multiple_url).cookies['csrftoken'].value
        response = self.client.post(self.multiple_url, {'answers': choices, 'csrfmiddlewaretoken': token})
        self.assertEqual(response.status_code, 200)

    def test_single_correct_answer_renders_read_only_result_at_detail_url(self):
        correct = self.single.choices.get(position=1)
        response = self.client.post(self.single_url, {'answers': [correct.pk]})
        self.assertTemplateUsed(response, 'questions/question_result.html')
        self.assertNotIn('Location', response)
        self.assertIs(response.context['is_correct'], True)
        self.assertContains(response, '정답입니다')
        self.assertContains(response, self.single.text)
        self.assertContains(response, self.single.explanation)
        self.assertContains(response, '<span class="badge text-bg-secondary">단일 정답</span>', html=True)
        self.assertNotContains(response, '<form')
        self.assertNotContains(response, '<input')
        self.assertNotContains(response, '다시 풀기')
        self.assertNotContains(response, 'quiz.js')

    def test_single_wrong_answer_is_marked_incorrect(self):
        wrong = self.single.choices.get(position=4)
        response = self.client.post(self.single_url, {'answers': [wrong.pk]})
        self.assertIs(response.context['is_correct'], False)
        self.assertContains(response, '오답입니다')

    def test_multiple_correct_answers_can_be_submitted_in_reverse_order(self):
        correct_ids = list(
            self.multiple.choices.filter(is_correct=True).order_by('-position')
            .values_list('pk', flat=True)
        )
        response = self.client.post(self.multiple_url, {'answers': correct_ids})
        self.assertIs(response.context['is_correct'], True)
        self.assertContains(response, '정답입니다')
        self.assertContains(response, '<span class="badge text-bg-secondary">복수 정답</span>', html=True)

    def test_multiple_mixed_answers_show_all_choice_states_in_position_order(self):
        ordered = list(self.multiple.choices.order_by('position'))
        response = self.client.post(self.multiple_url, {'answers': [ordered[2].pk, ordered[0].pk]})
        self.assertIs(response.context['is_correct'], False)
        self.assertContains(response, '오답입니다')
        html = response.content.decode()
        texts = [choice.text for choice in ordered]
        self.assertEqual(sorted(texts, key=html.index), texts)
        for choice, style, selected, correct in zip(
            ordered,
            ('border-success bg-success-subtle', 'border-success bg-success-subtle',
             'border-danger bg-danger-subtle', '', ''),
            (True, False, True, False, False),
            (True, True, False, False, False),
        ):
            with self.subTest(position=choice.position):
                classes = f'quiz-result-choice {style}' if style else 'quiz-result-choice'
                selected_badge = '<span class="badge text-bg-secondary">내가 선택한 답</span>' if selected else ''
                correct_badge = '<span class="badge text-bg-success">실제 정답</span>' if correct else ''
                self.assertContains(response, (
                    f'<li class="{classes}"><span class="question-text d-block">{choice.text}</span>'
                    f'{selected_badge}{correct_badge}</li>'
                ), html=True)

    def test_invalid_multiple_answers_show_validation_errors_without_grading(self):
        correct = self.multiple.choices.get(position=1)
        missing_id = self.multiple.choices.order_by('-pk').first().pk + 1
        for answers, message in (
            ([correct.pk], '서로 다른 답안을 2개 선택해 주세요.'),
            ([correct.pk, correct.pk], '서로 다른 답안을 2개 선택해 주세요.'),
            ([correct.pk, missing_id], '이 문제에 있는 선택지만 선택해 주세요.'),
        ):
            with self.subTest(answers=answers):
                response = self.client.post(self.multiple_url, {'answers': answers})
                self.assertTemplateUsed(response, 'questions/question_detail.html')
                self.assertNotIn('is_correct', response.context)
                self.assertContains(response, message, status_code=400)

    def test_next_question_link_uses_date_and_id_order(self):
        older = Question.objects.create(text='더 오래된 문제', is_published=True)
        Question.objects.filter(pk=older.pk).update(created_at=self.single.created_at - timedelta(days=1))
        older_url = reverse('questions:detail', args=[older.pk])
        for question, url, next_url in (
            (self.multiple, self.multiple_url, self.single_url),
            (self.single, self.single_url, older_url),
        ):
            with self.subTest(url=url):
                correct_ids = list(question.choices.filter(is_correct=True).values_list('pk', flat=True))
                response = self.client.post(url, {'answers': correct_ids})
                self.assertContains(response, f'<a class="btn btn-primary px-4" href="{next_url}">다음 문제</a>', html=True)
                self.assertTemplateUsed(self.client.get(next_url), 'questions/question_detail.html')

    def test_last_question_links_back_to_list(self):
        correct = self.single.choices.get(position=1)
        response = self.client.post(self.single_url, {'answers': [correct.pk]})
        list_url = reverse('questions:list')
        self.assertContains(response, f'<a class="btn btn-primary px-4" href="{list_url}">문제 목록으로 돌아가기</a>', html=True)
        self.assertNotContains(response, '다음 문제')
        self.assertTemplateUsed(self.client.get(list_url), 'questions/question_list.html')


class QuestionVerificationTests(TestCase):
    def test_question_has_multiple_verifications_and_deletes_them_on_cascade(self):
        question = Question.objects.create(text='검증 대상')
        for status, reason in (('PASS', ''), ('REVIEW', '추가 확인'), ('FAIL', '정답 오류')):
            verification = question.verifications.create(status=status, failure_reason=reason)
            verification.full_clean()
            verification.refresh_from_db()
            self.assertEqual((verification.status, verification.failure_reason), (status, reason))
            self.assertIsNotNone(verification.verified_at)
        self.assertEqual(question.verifications.count(), 3)
        question.refresh_from_db()
        self.assertFalse(question.is_published)
        question.delete()
        self.assertFalse(QuestionVerification.objects.exists())


class PublicationAdminTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser(username='publication-admin'))

    def test_question_admin_displays_and_filters_publication(self):
        published = Question.objects.create(text='공개 관리자 테스트', is_published=True)
        hidden = Question.objects.create(text='숨긴 관리자 테스트')
        list_url = reverse('admin:questions_question_changelist')
        response = self.client.get(list_url, {'is_published__exact': '1'})
        self.assertIn('is_published', response.context['cl'].list_display)
        self.assertContains(response, published.text)
        self.assertNotContains(response, hidden.text)
        add_page = self.client.get(reverse('admin:questions_question_add'))
        self.assertIn('is_published', add_page.context['adminform'].form.fields)

    def test_verification_admin_filters_and_displays_read_only_records(self):
        question = Question.objects.create(text='검증 대상')
        question.verifications.create(status='PASS')
        failure = question.verifications.create(status='FAIL', failure_reason='검증 실패 이유')
        list_url = reverse('admin:questions_questionverification_changelist')
        response = self.client.get(list_url, {'status__exact': 'FAIL'})
        self.assertEqual(list(response.context['cl'].result_list), [failure])
        self.assertContains(response, 'verified_at')
        change_url = reverse('admin:questions_questionverification_change', args=[failure.pk])
        response = self.client.get(change_url)
        self.assertContains(response, failure.failure_reason)
        self.assertEqual(
            tuple(response.context['adminform'].readonly_fields),
            ('question', 'status', 'failure_reason', 'verified_at'),
        )
        add_url = reverse('admin:questions_questionverification_add')
        delete_url = reverse('admin:questions_questionverification_delete', args=[failure.pk])
        self.assertEqual(self.client.get(add_url).status_code, 403)
        self.assertEqual(self.client.post(change_url, {'status': 'PASS'}).status_code, 403)
        self.assertEqual(self.client.post(delete_url, {'post': 'yes'}).status_code, 403)


class PublicationMigrationTests(TransactionTestCase):
    def test_existing_questions_and_choices_are_preserved_and_published(self):
        executor = MigrationExecutor(connection)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(executor.loader.graph.leaf_nodes()))
        before = [('questions', '0002_alter_choice_position')]
        after = [('questions', '0003_question_is_published_questionverification')]
        old_apps = executor.migrate(before).apps
        old_question = old_apps.get_model('questions', 'Question')
        old_choice = old_apps.get_model('questions', 'Choice')
        single = old_question.objects.create(text='기존 단일 문제', explanation='기존 해설')
        multiple = old_question.objects.create(text='기존 복수 문제', question_type='MULTIPLE')
        choice = old_choice.objects.create(question=single, text='기존 정답', position=1, is_correct=True)

        new_apps = MigrationExecutor(connection).migrate(after).apps
        migrated_question = new_apps.get_model('questions', 'Question')
        migrated_single = migrated_question.objects.get(pk=single.pk)
        self.assertEqual(migrated_single.text, single.text)
        self.assertEqual(migrated_single.explanation, single.explanation)
        self.assertEqual(migrated_single.created_at, single.created_at)
        self.assertEqual(migrated_single.choices.get(pk=choice.pk).text, choice.text)
        self.assertEqual(migrated_question.objects.get(pk=multiple.pk).question_type, 'MULTIPLE')
        self.assertCountEqual(
            migrated_question.objects.filter(is_published=True).values_list('pk', flat=True),
            [single.pk, multiple.pk],
        )
        self.assertFalse(migrated_question.objects.create(text='신규 문제').is_published)
