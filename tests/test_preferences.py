import tempfile
import unittest
from pathlib import Path
from unittest import mock

from editroom import preferences, writer


class IndustryLearningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'preferences.json'

    def test_new_industry_discovery_reuse_and_feedback(self):
        proposal = {'name':'家政保洁', 'terms':['深度清洁','开荒保洁','优惠','虚构词','洁净家']}
        industry, terms = preferences.resolve_industry('洁净家', ['洁净家提供深度清洁和开荒保洁优惠'], proposal, path=self.path)
        self.assertEqual((industry, terms), ('家政保洁', ['深度清洁','开荒保洁']))
        self.assertFalse(self.path.exists())
        preferences.observe(industry, 'a', terms, ['软陶星芒'], terms=terms, path=self.path)
        self.assertEqual(preferences.classify('另一家', '提供开荒保洁', path=self.path), industry)
        proposal['name'] = '家庭清洁'
        self.assertEqual(preferences.resolve_industry('另一家', ['深度清洁和开荒保洁'], proposal, path=self.path)[0], industry)
        preferences.observe(industry, 'b', [], ['软陶星芒'], terms=['擦窗'], path=self.path)
        self.assertEqual(preferences.guidance(industry,self.path)['stickers']['软陶星芒'],2)
        preferences.apply_suggestion({'preferences':{'sticker_density':'增加'}}, industry=industry, path=self.path)
        self.assertFalse(preferences.guidance('通用',self.path)['profile'])
        key = next(iter(preferences.load(self.path)['industries'][industry]['samples']))
        preferences.record_feedback('rejected', context={'industry':industry,'sample':key}, path=self.path)
        self.assertEqual(preferences.classify('', '开荒保洁', path=self.path),'通用')
        self.assertEqual(preferences.classify('', '擦窗', path=self.path),industry)

    def test_incidental_mention_does_not_block_discovery(self):
        result = preferences.resolve_industry('洁净家', ['酒店也可预约开荒保洁和玻璃清洗'],
            {'name':'家政', 'terms':['开荒保洁','玻璃清洗']}, path=self.path)
        self.assertEqual(result[0], '家政')

    def test_weak_evidence_not_saved(self):
        for proposal in [None, {'name':'花艺','terms':['花束','花束','优惠']}, {'name':'某某旗舰店','terms':['花束','插花']}]:
            self.assertEqual(preferences.resolve_industry('商家', ['花束插花优惠'], proposal, path=self.path), ('通用', []))
        self.assertFalse(self.path.exists())

    def test_planner_returns_new_industry(self):
        import json
        proposal = {'name':'花艺','terms':['花束','插花']}
        payload = {'industry':proposal, 'lines':[{'i':1,'text':'花束插花'}]}
        with mock.patch.object(writer, '_post', return_value={'choices':[{'message':{'content':json.dumps(payload)}}]}) as post:
            brief = writer.combined_plan([(0,2,'花束插花')],remote={'api_key':'test'},industries=['餐饮'])
        self.assertEqual(brief.industry,proposal)
        self.assertIn('餐饮',post.call_args.args[0]['messages'][0]['content'])

    def test_regional_restaurant_categories(self):
        for name in ('铁锅鸡', '柴火鸡', '烤全羊', '干锅鱼'):
            self.assertEqual(preferences.classify('', name, path=self.path), '餐饮')

    def test_flash_feedback_is_local_and_reversible(self):
        ctx = {'industry': '餐饮'}
        preferences.record_feedback('revision','闪切',context=ctx,path=self.path)
        self.assertEqual(preferences.guidance('餐饮',self.path)['short_shot'],1.2)
        self.assertEqual(preferences.guidance('住宿',self.path)['short_shot'],1.)
        preferences.record_feedback('accepted','镜头',context=ctx,path=self.path)
        self.assertEqual(preferences.guidance('餐饮',self.path)['short_shot'],1.)

    def test_detection(self):
        for name, terms in preferences.INDUSTRIES.items():
            self.assertEqual(preferences.classify('', terms), name)
        self.assertEqual(preferences.classify('', '酒店火锅'), '通用')
        self.assertEqual(preferences.classify('某某酒店', '楼下有火锅'), '住宿')

    def test_train_deduplicate_and_revoke(self):
        from editroom import delivery
        def picked():
            scores = preferences.guidance('美业', self.path)['stickers']
            return delivery._pick_sticker('穿戴甲', {}, set(), scores)
        first = picked()
        for source in ['a', 'a']:
            preferences.observe('美业', source, [], ['软陶星芒'], path=self.path)
        self.assertEqual(picked(), first)
        preferences.observe('美业', 'b', [], ['软陶星芒'], path=self.path)
        self.assertEqual(picked(), delivery._sticker_table()['软陶星芒'])
        self.assertNotIn('软陶星芒', preferences.guidance('财税', self.path)['stickers'])
        self.assertIsNone(delivery._pick_sticker('无关语句', {}, set(), {'软陶星芒': 99}))
        key = list(preferences.load(self.path)['industries']['美业']['samples'])[-1]
        preferences.record_feedback('rejected', context={'industry':'美业', 'sample':key}, path=self.path)
        preferences.observe('美业', 'b', [], ['软陶星芒'], path=self.path)
        self.assertEqual(picked(), first)

    def test_profile_upgrade(self):
        preferences.save({'version':1, 'profile':{'sticker_density':'丰富'}, 'feedback':[{'note':'旧反馈'}]}, self.path)
        preferences.apply_suggestion({'preferences':{'sticker_density':'减少'}}, industry='住宿', path=self.path)
        self.assertEqual(preferences.density(preferences.guidance('住宿',self.path),'sticker_density'), -1)
        self.assertEqual(preferences.density(preferences.guidance('财税',self.path),'sticker_density'), 1)
        data = preferences.load(self.path)
        self.assertFalse(preferences.feedback_for(data, '财税'))
        self.assertEqual(len(preferences.feedback_for(data, '通用')), 1)
        self.assertEqual(data['version'], 2)

    def test_export_only_learns_checked_industry_terms(self):
        from editroom import delivery
        from editroom.model import MediaAsset
        report = delivery.Delivery(self.path, 12, 3, 8, 3, 2, 0, industry='财税', _flowers=[('某店会计99元', 1, 2, 'category')])
        with mock.patch.object(preferences, 'profile_path', return_value=self.path), \
             mock.patch.object(delivery, 'probe_media', return_value=MediaAsset('source.mp4', 'source', 12, 720, 1282, 30, True)), \
             mock.patch.object(delivery, 'build', return_value=report), \
             mock.patch('editroom.export.export_media', return_value=mock.Mock(duration=12)), \
             mock.patch.object(delivery, 'check_delivery') as check:
            check.return_value = [('字幕', False, '')]
            delivery.deliver('source.mp4', self.path.with_suffix('.mp4'))
            self.assertFalse(self.path.exists())
            report.industry = '花艺'
            report._industry_terms = ['插花','花束']
            delivery.deliver('flowers.mp4', self.path.with_suffix('.mp4'))
            self.assertFalse(self.path.exists())
            check.return_value = [('字幕', True, '')]
            delivery.deliver('flowers.mp4', self.path.with_suffix('.mp4'))
            self.assertIn('花艺', preferences.catalog())
            report.industry = '财税'
            report._industry_terms = []
            delivery.deliver('source.mp4', self.path.with_suffix('.mp4'))
            self.assertEqual(preferences.guidance('财税')['count'], 2)
            self.assertNotIn('某店', self.path.read_text(encoding='utf8'))


class PreferenceProfileTests(unittest.TestCase):
    def test_feedback_is_saved_and_capped(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "preferences.json"
            for index in range(205):
                preferences.record_feedback("revision", "节奏", str(index), path=path)
            data = preferences.load(path)
            self.assertEqual(len(data["feedback"]), 200)
            self.assertEqual(data["feedback"][-1]["note"], "204")

    def test_apply_suggestion_only_keeps_supported_preferences(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "preferences.json"
            data = preferences.apply_suggestion(
                {
                    "summary": "节奏更紧",
                    "preferences": {"pace": "fast", "unknown": "discard"},
                },
                path=path,
            )
            self.assertEqual(data["profile"], {"pace": "fast"})
            self.assertEqual(data["suggestions"][0]["summary"], "节奏更紧")

    def test_api_summary_sends_feedback_and_parses_json(self):
        with mock.patch.object(
            writer,
            "ask",
            return_value='{"summary":"节奏更紧","preferences":{"pace":"fast","unknown":"x"}}',
        ) as ask:
            result = writer.summarize_preferences(
                [{"outcome": "revision", "reason": "节奏", "note": "再紧一点"}],
                {"api_key": "key"},
            )
        self.assertEqual(result["preferences"], {"pace": "fast"})
        ask.assert_called_once()

    def test_api_summary_without_feedback_does_not_call_api(self):
        with mock.patch.object(writer, "ask") as ask:
            self.assertIsNone(writer.summarize_preferences([], {"api_key": "key"}))
        ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
