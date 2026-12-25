import unittest
from unittest.mock import patch
from types import SimpleNamespace
import requests
from qtranslate.local_llm import Model, normalize_url, list_models, translate
from qtranslate.llm_settings_window import LLMSettingsWindow, AUTO


class Response:
    def __init__(self, data, status=200):
        self.payload, self.status_code, self.ok = data, status, status < 400
    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class Session:
    def __init__(self, routes):
        self.routes, self.calls = routes, []
        self.trust_env = True
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        result = self.routes[(method, url)]
        if isinstance(result, Exception): raise result
        if callable(result): result = result(kwargs)
        return result
    def get(self, url, **kwargs): return self.request('GET', url, **kwargs)
    def post(self, url, **kwargs): return self.request('POST', url, **kwargs)


def lm_routes(options=('off', 'on')):
    return {
        ('GET', 'http://localhost:1234/api/v1/models'): Response({'models': [
            {'key': 'vectors', 'type': 'embedding'},
            {'key': 'cold', 'type': 'llm'},
            {'key': 'chat', 'type': 'llm', 'loaded_instances': [{'id': 'chat'}],
             'capabilities': {'reasoning': {'allowed_options': list(options)}}}]}),
        ('POST', 'http://localhost:1234/api/v1/chat'): Response({'output': [
            {'type': 'reasoning', 'content': 'hidden'}, {'type': 'message', 'content': ' Перевод '}]})}


class LocalLLMTests(unittest.TestCase):
    def test_url_normalization(self):
        for suffix in ('', '/', '/v1', '/v1/', '/api/v1'):
            self.assertEqual(normalize_url('LM Studio', 'http://localhost:1234'+suffix), 'http://localhost:1234/v1')
        for suffix in ('', '/api', '/v1'):
            self.assertEqual(normalize_url('Ollama', 'http://localhost:11434'+suffix), 'http://localhost:11434')
        self.assertEqual(normalize_url('LM Studio', 'https://example.test/proxy/v1'), 'https://example.test/proxy/v1')
    def test_invalid_addresses_rejected(self):
        for value in ('', 'localhost:1234', 'file:///x', 'http://x:bad', 'http://user:pass@x',
                      'http://x/?token=secret', 'http://x/#fragment', 'http://x/a b', 'http://x/v1/chat/completions'):
            with self.subTest(value=value), self.assertRaises(ValueError): normalize_url('LM Studio', value)
    def test_auto_uses_loaded_chat_not_embedding(self):
        session = Session(lm_routes())
        with patch('qtranslate.local_llm.requests.Session', return_value=session):
            result = translate('Text', 'Translate', 'LM Studio', dict(url='http://localhost:1234', model='', disable_thinking=True))
        self.assertEqual(result, 'Перевод')
        body = session.calls[-1][2]['json']
        self.assertEqual(body['model'], 'chat')
        self.assertEqual(body['reasoning'], 'off')
        self.assertFalse(body['store'])
        self.assertFalse(session.trust_env)
    def test_unsupported_thinking_and_unchecked_use_server_default(self):
        for options, disable in ((('on',), True), ((), True), (('low','high'), True), (('off','on'), False)):
            session = Session(lm_routes(options))
            with patch('qtranslate.local_llm.requests.Session', return_value=session):
                translate('Text','Translate','LM Studio',dict(url='http://localhost:1234',model='chat',disable_thinking=disable))
            self.assertNotIn('reasoning', session.calls[-1][2]['json'])
    def test_missing_explicit_model_is_not_silently_replaced(self):
        session = Session(lm_routes())
        with patch('qtranslate.local_llm.requests.Session', return_value=session), self.assertRaisesRegex(RuntimeError,'выбранная модель'):
            translate('Text','Translate','LM Studio',dict(url='http://localhost:1234',model='deleted'))
        self.assertEqual(len(session.calls), 1)
    def test_legacy_lm_filters_embeddings_without_unverified_reasoning_flag(self):
        session = Session({
            ('GET','http://localhost:1234/api/v1/models'): Response({},404),
            ('GET','http://localhost:1234/v1/models'): Response({'data':[{'id':'text-embedding-test'},{'id':'chat'}]}),
            ('POST','http://localhost:1234/v1/chat/completions'): Response({'choices':[{'message':{'content':'<think>hidden</think>Done'},'finish_reason':'stop'}]})})
        with patch('qtranslate.local_llm.requests.Session', return_value=session):
            self.assertEqual(translate('x','p','LM Studio',dict(url='http://localhost:1234/v1',model='')), 'Done')
        self.assertNotIn('reasoning_effort', session.calls[-1][2]['json'])
        self.assertEqual(session.calls[-1][2]['json']['model'],'chat')
    def test_ollama_capabilities_filter_and_thinking(self):
        for options in ([False,True], ['low','medium','high'], [], [False]):
            session = Session({
                ('GET','http://localhost:11434/api/tags'):Response({'models':[{'name':'vectors'},{'name':'chat'}]}),
                ('POST','http://localhost:11434/api/show'):lambda kw: Response({'capabilities':['embedding']} if kw['json']['model']=='vectors' else {'capabilities':['completion'],'thinking':{'values':options}}),
                ('POST','http://localhost:11434/api/chat'):Response({'message':{'content':'Done','thinking':'hidden'},'done':True})})
            with patch('qtranslate.local_llm.requests.Session',return_value=session):
                self.assertEqual(translate('x','p','Ollama',dict(url='http://localhost:11434',model='')), 'Done')
            body=session.calls[-1][2]['json']
            self.assertEqual(body['model'],'chat')
            self.assertEqual('think' in body, False in options)
            self.assertFalse(body['stream'])
    def test_network_error_is_actionable(self):
        session=Session({('GET','http://localhost:1234/api/v1/models'):requests.ConnectionError()})
        with patch('qtranslate.local_llm.requests.Session',return_value=session), self.assertRaisesRegex(RuntimeError,'сервер недоступен'):
            list_models('LM Studio','http://localhost:1234')
    def test_http_errors_do_not_trigger_other_endpoint(self):
        session=Session({('GET','http://localhost:1234/api/v1/models'):Response({'error':{'message':'Unauthorized'}},401)})
        with patch('qtranslate.local_llm.requests.Session',return_value=session), self.assertRaisesRegex(RuntimeError,'Unauthorized'):
            list_models('LM Studio','http://localhost:1234')
        self.assertEqual(len(session.calls),1)
    def test_empty_native_response_rejected(self):
        routes=lm_routes()
        routes[('POST','http://localhost:1234/api/v1/chat')]=Response({'output':[{'type':'reasoning','content':'hidden'}]})
        with patch('qtranslate.local_llm.requests.Session',return_value=Session(routes)), self.assertRaisesRegex(RuntimeError,'законченный'):
            translate('x','p','LM Studio',dict(url='http://localhost:1234',model='chat'))

    def test_loaded_instance_alias_is_available(self):
        routes=lm_routes()
        routes[('GET','http://localhost:1234/api/v1/models')].payload['models'][-1]['loaded_instances']=[{'id':'custom-alias'}]
        with patch('qtranslate.local_llm.requests.Session',return_value=Session(routes)):
            self.assertIn('custom-alias',[m.name for m in list_models('LM Studio','http://localhost:1234')])

    def test_bad_json_and_unfinished_thinking_rejected(self):
        for payload in (ValueError('bad JSON'), {'output':[{'type':'message','content':'<think>unfinished'}]}):
            routes=lm_routes()
            routes[('POST','http://localhost:1234/api/v1/chat')]=Response(payload)
            with patch('qtranslate.local_llm.requests.Session',return_value=Session(routes)), self.assertRaises(RuntimeError):
                translate('x','p','LM Studio',dict(url='http://localhost:1234',model='chat'))

    def test_embedding_only_server_reports_no_translation_models(self):
        routes=lm_routes()
        routes[('GET','http://localhost:1234/api/v1/models')].payload['models']=[{'key':'vectors','type':'embedding'}]
        with patch('qtranslate.local_llm.requests.Session',return_value=Session(routes)), self.assertRaisesRegex(RuntimeError,'нет доступных'):
            translate('x','p','LM Studio',dict(url='http://localhost:1234',model=''))


class Widget:
    def __init__(self, value=''): self.value,self.options=value,{}
    def get(self): return self.value
    def set(self,value): self.value=value
    def configure(self,**kw): self.options.update(kw)


class DialogStateTests(unittest.TestCase):
    def dialog(self):
        return SimpleNamespace(ticket=object(),model=Widget('selected'), status=Widget(),catalog=[],update_thinking_note=lambda:None)
    def test_late_response_ignored(self):
        dialog=self.dialog()
        LLMSettingsWindow.apply_result(dialog,object(),[Model('wrong')],'')
        self.assertEqual(dialog.model.get(),'selected')
        self.assertEqual(dialog.catalog,[])
    def test_error_keeps_selected_model(self):
        dialog=self.dialog()
        LLMSettingsWindow.apply_result(dialog,dialog.ticket,[],'offline')
        self.assertEqual(dialog.model.get(),'selected')
    def test_missing_selection_preserved_with_warning(self):
        dialog=self.dialog()
        LLMSettingsWindow.apply_result(dialog,dialog.ticket,[Model('other')],'')
        self.assertEqual(dialog.model.get(),'selected')
        self.assertIn('не найдена',dialog.status.options['text'])
        self.assertIn(AUTO,dialog.model.options['values'])
    def test_refresh_preserves_auto(self):
        dialog=self.dialog(); dialog.model.set(AUTO)
        LLMSettingsWindow.apply_result(dialog,dialog.ticket,[Model('chat')],'')
        self.assertEqual(dialog.model.get(),AUTO)

    def test_address_change_invalidates_reply_and_model(self):
        dialog=self.dialog()
        dialog.filling=False; dialog.active='LM Studio'
        dialog.endpoint='http://localhost:1234/v1'
        dialog.url=Widget('http://localhost:4321')
        dialog.pending=None
        dialog.after=lambda delay,callback: 'scheduled'
        dialog.refresh=lambda:None
        LLMSettingsWindow.url_changed(dialog)
        self.assertIsNone(dialog.ticket)
        self.assertEqual(dialog.model.get(),AUTO)
        self.assertEqual(dialog.endpoint,'http://localhost:4321/v1')

    def test_canonical_same_address_keeps_model(self):
        dialog=self.dialog()
        dialog.filling=False; dialog.active='LM Studio'
        dialog.endpoint='http://localhost:1234/v1'; dialog.url=Widget('http://localhost:1234/')
        dialog.pending=None; dialog.after=lambda delay,callback:'scheduled'; dialog.refresh=lambda:None
        LLMSettingsWindow.url_changed(dialog)
        self.assertEqual(dialog.model.get(),'selected')
