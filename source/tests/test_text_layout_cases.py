import unittest
from qtranslate.text_processing import ocr_text_for_translation as prepare, translate_ocr_units
from qtranslate.ocr_layout import assemble_ocr_groups, OCRText


class TextLayoutCases(unittest.TestCase):
    def test_real_four_row_notice_with_middle_dot_bullets(self):
        source = '厨神助手2.0正式上线\n下一阶段目标：A星\n·建立古法认证餐品牌照\n·开设首间旗舰店'
        self.assertEqual(source, prepare(source))
        calls = []
        def provider(text, target_language=None):
            calls.append(text)
            return 'Перевод ' + str(len(calls)), 'zh', 'ru', 'Yandex'
        result = translate_ocr_units(prepare(source), provider)[0]
        self.assertEqual('Перевод 1\nПеревод 2\n·Перевод 3\n·Перевод 4', result)
        self.assertEqual(['厨神助手2.0正式上线', '下一阶段目标：A星', '建立古法认证餐品牌照', '开设首间旗舰店'], calls)

    def test_ocr_bullet_variants_without_spaces(self):
        for bullet in '•·∙⋅‧・●▪◦':
            source = f'{bullet}第一项\n{bullet}第二项'
            with self.subTest(bullet=bullet):
                self.assertEqual(source, prepare(source))

    def test_real_centered_notice_with_lost_first_full_stop(self):
        values = [('定制供应链已激活', 26, 505, 0, 126),
                  ('首批食材已送达·', 38, 485, 87, 214),
                  ('请查收。', 137, 354, 192, 287)]
        def groups_for(values):
            return [dict(items=[dict(text=text, left=left, right=right,
                    top=top, bottom=bottom, height=bottom-top)])
                    for text, left, right, top, bottom in values]
        merge = lambda fragments: ''.join(text for text, _, _ in fragments)
        recognized = assemble_ocr_groups(groups_for(values), merge)
        self.assertTrue(recognized.preserve_lines)
        # The app strips recognition text before handing it to translation.
        self.assertEqual('定制供应链已激活\n首批食材已送达·\n请查收。', prepare(recognized.strip()))
        calls = []
        def provider(text, target_language=None):
            calls.append(text)
            return ('Перевод', 'zh', 'ru', 'Yandex')
        self.assertEqual('Перевод\nПеревод\nПеревод',
                         translate_ocr_units(prepare(recognized.strip()), provider)[0])
        self.assertEqual(3, len(calls))
        no_stops = [(text.rstrip('·。'), l, r, t, b) for text,l,r,t,b in values]
        self.assertEqual('定制供应链已激活\n首批食材已送达\n请查收',
                         prepare(assemble_ocr_groups(groups_for(no_stops), merge).strip()))
        left_aligned = [(t, 26, r-l+26, top, bottom) for t,l,r,top,bottom in values]
        self.assertFalse(assemble_ocr_groups(groups_for(left_aligned), merge).preserve_lines)

    def test_auto_cases(self):
        cases = [
            ('This is\na wrapped sentence.', 'This is a wrapped sentence.'),
            ('这是第一\n句话。\n这是第二句。', '这是第一句话。\n这是第二句。'),
            ('今日は\n暑いですね。\n明日は？', '今日は暑いですね。\n明日は？'),
            ('Dr.\nSmith arrived.', 'Dr. Smith arrived.'),
            ('See fig. 3.14\nfor details.', 'See fig. 3.14 for details.'),
            ('А.\nПушкин', 'А. Пушкин'),
            ('state-of-\nthe-art', 'state-of-the-art'),
            ('trans\u00ad\nlation', 'translation'),
            ('• One\n• Two\nConclusion.', '• One\n• Two\nConclusion.'),
            ('1. First\n  continued\n2. Second', '1. First continued\n2. Second'),
            ('一、第一项\n二、第二项', '一、第一项\n二、第二项'),
            ('☐ First\n☑ Second', '☐ First\n☑ Second'),
            ('• Parent\n  • Child\n    continued\n• Next', '• Parent\n  • Child continued\n• Next'),
            ('[First]\n[Second\nConclusion.', '[First]\n[Second\nConclusion.'),
            ('Title:\nBody wraps\nhere', 'Title:\nBody wraps here'),
            ('Health: 100\nMana: 50', 'Health: 100\nMana: 50'),
            ('生命值：100\n魔法值：50', '生命值：100\n魔法值：50'),
            ('## Heading\nBody text.', '## Heading\nBody text.'),
            ('Name\tValue\nHealth\t100', 'Name\tValue\nHealth\t100'),
            ('Name | Value\nHealth | 100', 'Name | Value\nHealth | 100'),
            ('Hello.\r\nWorld!', 'Hello.\nWorld!'),
            ('One.\u2028Two.\u2029Three.', 'One.\nTwo.\n\nThree.'),
            ('REALLY?\nHITTING ON\nME JUST\nBECAUSE\nI’M A GIRL\nNOW?', 'REALLY?\nHITTING ON ME JUST BECAUSE I’M A GIRL NOW?'),
        ]
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(expected, prepare(source))

    def test_strict_mode_for_ambiguous_content(self):
        for source in ('Start\nSettings\nExit', 'Roses are red\nViolets are blue',
                       '  Name\tValue\n  Health\t100', 'First\n\n\nSecond',
                       'print(x)\n    return x', '第一行\n第二行'):
            self.assertEqual(source, prepare(source, preserve_lines=True))

    def test_explicit_off_overrides_ocr_layout_hint(self):
        for hint in (False, True):
            source = OCRText('First line.\nSecond line!\nThird line?', preserve_lines=hint)
            self.assertEqual('First line. Second line! Third line?', prepare(source.strip(), False))
            self.assertEqual(str(source), prepare(source.strip(), True))
            self.assertTrue(source.preserve_lines == hint)

    def test_off_joins_cjk_and_normalizes_line_endings(self):
        self.assertEqual('今日は暑い。明日は？', prepare(OCRText('今日は暑い。\n明日は？', True), False))
        self.assertEqual('One. Two.\n\nThree.', prepare('One.\r\nTwo.\u2029Three.', False))

    def test_off_preserves_explicit_structure(self):
        for source in ('• One\n• Two', '[One]\n[Two]', 'Name\tValue\nHealth\t100',
                       'First paragraph.\n\nSecond paragraph.', 'Health: 100\nMana: 50'):
            self.assertEqual(source, prepare(OCRText(source, True), False))

    def test_switch_changes_translation_request_units(self):
        source = OCRText('Hello.\nWorld!', True)
        for preserve, expected in ((False, ['Hello. World!']), (True, ['Hello. World!']),
                                   (False, ['Hello. World!'])):
            calls = []
            def provider(text, target_language=None):
                calls.append(text)
                return text, 'en', 'ru', 'test'
            translate_ocr_units(prepare(source, preserve), provider)
            self.assertEqual(expected, calls)

    def test_translation_preserves_cells_markers_indents_and_paragraphs(self):
        calls = []
        def provider(text, target_language=None):
            calls.append((text, target_language))
            return 'Перевод\nтекста', 'en', 'ru', 'Google'
        source = '• First\n  2. Second\n\n【Third】\nName\t100\nLabel | 20'
        result = translate_ocr_units(source, provider)
        self.assertEqual('• Перевод текста\n  2. Перевод текста\n\n【Перевод текста】\nПеревод текста\t100\nПеревод текста | 20', result[0])
        self.assertEqual(5, len(calls))
        self.assertTrue(all(target == 'ru' for _, target in calls[1:]))

    def test_repeated_entries_keep_positions_but_reuse_translation(self):
        calls = []
        def provider(text, target_language=None):
            calls.append(text)
            return 'Да', 'en', 'ru', 'Yandex'
        self.assertEqual('Да\nДа\n\nДа', translate_ocr_units('Yes\nYes\n\nYes', provider)[0])
        self.assertEqual(['Yes'], calls)

    def test_provider_failure_does_not_return_a_truncated_list(self):
        def provider(text, target_language=None):
            if text == 'Second':
                raise RuntimeError('network failed')
            return 'Первый', 'en', 'ru', 'Google'
        with self.assertRaisesRegex(RuntimeError, 'network failed'):
            translate_ocr_units('First\nSecond', provider)

    def test_geometry_keeps_large_gaps_and_cells(self):
        def item(text, left, top):
            return dict(text=text, left=left, right=left+40, top=top, bottom=top+20, height=20)
        groups = [dict(items=[item('A', 0, 0), item('B', 150, 0)]),
                  dict(items=[item('C', 0, 24)]), dict(items=[item('D', 0, 100)])]
        merge = lambda fragments: ' '.join(text for text, _, _ in fragments)
        self.assertEqual('A\tB\nC\n\nD', assemble_ocr_groups(groups, merge))
