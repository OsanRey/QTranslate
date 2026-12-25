"""Local translation transports and shared, capability-aware model discovery."""
from dataclasses import dataclass
import re
from urllib.parse import urlsplit, urlunsplit
import requests

PROVIDERS = ('LM Studio', 'Ollama')


def normalize_url(provider, value):
    if provider not in PROVIDERS:
        raise ValueError('Неизвестный LLM-сервис')
    value = value.strip().rstrip('/')
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as error:
        raise ValueError('Некорректный адрес сервера') from error
    if (parts.scheme not in ('http', 'https') or not parts.hostname or
            parts.username or parts.password or parts.query or parts.fragment or
            any(c.isspace() for c in value)):
        raise ValueError('Укажите HTTP(S)-адрес сервера без пароля, параметров и #')
    path = parts.path.rstrip('/')
    for suffix in ('/api/v1', '/api/v0', '/v1', '/api'):
        if path.endswith(suffix):
            path = path[:-len(suffix)]
            break
    if path.endswith(('/chat', '/models', '/tags', '/completions')):
        raise ValueError('Укажите базовый адрес сервера, а не адрес запроса')
    if provider == 'LM Studio':
        path += '/v1'
    return urlunsplit((parts.scheme, parts.netloc, path, '', ''))


@dataclass(frozen=True)
class Model:
    name: str
    native: bool = False
    loaded: bool = False
    thinking: tuple = ()

    @property
    def thinking_note(self):
        if 'off' in self.thinking or False in self.thinking:
            return 'Think: отключение поддерживается'
        if self.thinking:
            return 'Think: отключение недоступно; режим сервера'
        return 'Think: управление не заявлено; режим сервера'


def _data(response, provider):
    try:
        data = response.json()
    except ValueError as error:
        raise RuntimeError(f'{provider}: сервер вернул не JSON (HTTP {response.status_code})') from error
    if not response.ok:
        error = data.get('error', '') if isinstance(data, dict) else ''
        if isinstance(error, dict):
            error = error.get('message') or error.get('type')
        raise RuntimeError(f'{provider}: {error or "HTTP " + str(response.status_code)}')
    if not isinstance(data, dict):
        raise RuntimeError(f'{provider}: неожиданный формат ответа')
    return data


def _embedding(name):
    return 'embed' in name.lower() or 'rerank' in name.lower()


def _list_models(provider, base, session):
    if provider == 'LM Studio':
        response = session.get(base.removesuffix('/v1') + '/api/v1/models', timeout=(5, 10))
        if response.status_code not in (404, 405):
            data = _data(response, provider)
            if isinstance(data.get('models'), list):
                models = []
                for row in data['models']:
                    if row.get('type') not in ('llm', 'vlm'):
                        continue
                    options = (row.get('capabilities') or {}).get('reasoning') or {}
                    name = row.get('key')
                    if not isinstance(name, str) or not name:
                        continue
                    thinking = tuple(options.get('allowed_options') or ())
                    models.append(Model(name, True, bool(row.get('loaded_instances')), thinking))
                    for instance in row.get('loaded_instances') or []:
                        alias = instance.get('id')
                        if isinstance(alias, str) and alias and alias != name:
                            models.append(Model(alias, True, True, thinking))
                unique = {model.name: model for model in models}
                return sorted(unique.values(), key=lambda model: not model.loaded)
        data = _data(session.get(base + '/models', timeout=(5, 10)), provider)
        if not isinstance(data.get('data'), list):
            raise RuntimeError(f'{provider}: отсутствует список моделей')
        return [Model(row['id']) for row in data['data'] if isinstance(row.get('id'), str)
                and not _embedding(row['id']) and row.get('type') not in ('embedding', 'embeddings')]
    data = _data(session.get(base + '/api/tags', timeout=(5, 10)), provider)
    if not isinstance(data.get('models'), list):
        raise RuntimeError(f'{provider}: отсутствует список моделей')
    models = []
    for row in data['models']:
        name = row.get('name')
        if not isinstance(name, str) or not name or _embedding(name):
            continue
        response = session.post(base + '/api/show', json={'model': name}, timeout=(5, 10))
        details = {} if response.status_code in (404, 405) else _data(response, provider)
        capabilities = details.get('capabilities')
        if isinstance(capabilities, list) and 'completion' not in capabilities:
            continue
        options = (details.get('thinking') or {}).get('values') or ()
        models.append(Model(name, thinking=tuple(options)))
    return models


def list_models(provider, url):
    base = normalize_url(provider, url)
    try:
        with requests.Session() as session:
            session.trust_env = False  # local servers must not use system HTTP proxies
            return _list_models(provider, base, session)
    except requests.RequestException as error:
        raise RuntimeError(f'{provider}: сервер недоступен или истекло время ожидания') from error


def translate(text, prompt, provider, settings):
    base = normalize_url(provider, settings['url'])
    try:
        with requests.Session() as session:
            session.trust_env = False
            models = _list_models(provider, base, session)
            selected = settings.get('model', '').strip()
            if selected:
                model = next((m for m in models if m.name == selected), None)
                if model is None:
                    raise RuntimeError(f'{provider}: выбранная модель отсутствует или не поддерживает чат. Обновите список моделей в настройках.')
            else:
                model = next(iter(models), None)
            if model is None:
                raise RuntimeError(f'{provider}: нет доступных моделей для перевода')
            disable = settings.get('disable_thinking', True)
            if provider == 'LM Studio' and model.native:
                payload = dict(model=model.name, input=text, system_prompt=prompt,
                               temperature=0, stream=False, store=False)
                if disable and 'off' in model.thinking:
                    payload['reasoning'] = 'off'
                data = _data(session.post(base.removesuffix('/v1') + '/api/v1/chat',
                    json=payload, timeout=(5, 180)), provider)
                result = '\n'.join(item['content'] for item in data.get('output', [])
                    if item.get('type') == 'message' and isinstance(item.get('content'), str))
            else:
                payload = dict(model=model.name, messages=[{'role': 'system', 'content': prompt},
                    {'role': 'user', 'content': text}], stream=False)
                if provider == 'Ollama':
                    payload['options'] = {'temperature': 0}
                    if disable and False in model.thinking:
                        payload['think'] = False
                    endpoint = base + '/api/chat'
                else:
                    payload['temperature'] = 0
                    endpoint = base + '/chat/completions'
                data = _data(session.post(endpoint, json=payload, timeout=(5, 180)), provider)
                if provider == 'Ollama':
                    if data.get('done_reason') == 'length':
                        raise RuntimeError('Ollama: перевод обрезан лимитом генерации')
                    result = (data.get('message') or {}).get('content')
                else:
                    choices = data.get('choices') or []
                    choice = choices[0] if choices else {}
                    if choice.get('finish_reason') == 'length':
                        raise RuntimeError('LM Studio: перевод обрезан лимитом генерации')
                    result = (choice.get('message') or {}).get('content')
            if not isinstance(result, str):
                raise RuntimeError(f'{provider}: в ответе отсутствует текст перевода')
            result = re.sub(r'<think>.*?</think>\s*', '', result, flags=re.I | re.S)
            if '<think>' in result.lower() or not result.strip():
                raise RuntimeError(f'{provider}: модель не вернула законченный текст перевода')
            return result.strip()
    except requests.RequestException as error:
        raise RuntimeError(f'{provider}: ошибка соединения или превышено время ожидания ответа') from error
