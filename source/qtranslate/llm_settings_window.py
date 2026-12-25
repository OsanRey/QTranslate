"""LLM settings dialog. Network workers never access Tk widgets."""
import threading
import tkinter as tk
import customtkinter as ctk
from .local_llm import PROVIDERS, normalize_url, list_models

AUTO = 'Автовыбор'


class LLMSettingsWindow(ctk.CTkToplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.drafts = {p: dict(app.llm_settings[p]) for p in PROVIDERS}
        self.active = None
        self.endpoint = None
        self.ticket = None
        self.pending = None
        self.filling = False
        self.catalog = []
        self.overrideredirect(True)
        self.attributes('-topmost', True)
        self.geometry(f'490x440+{max(0, app.winfo_pointerx()-490)}+{max(0, app.winfo_pointery()-440)}')
        ctk.CTkLabel(self, text='Настройки локального LLM', font=('Arial', 18, 'bold')).pack(pady=(18, 12))
        self.provider = ctk.CTkOptionMenu(self, values=list(PROVIDERS), width=420, command=self.select_provider)
        self.provider.pack()
        ctk.CTkLabel(self, text='Адрес сервера', width=420, anchor='w').pack(pady=(10, 2))
        self.url = tk.StringVar(master=self)
        self.url_entry = ctk.CTkEntry(self, textvariable=self.url, width=420)
        self.url_entry.pack()
        ctk.CTkLabel(self, text='Модель (можно ввести идентификатор)', width=420, anchor='w').pack(pady=(10, 2))
        self.model = ctk.CTkComboBox(self, values=[AUTO], width=420, command=lambda _: self.update_thinking_note())
        self.model.pack()
        self.model.bind('<KeyRelease>', lambda _: self.update_thinking_note())
        self.status = ctk.CTkLabel(self, text='', width=420, height=48, wraplength=420)
        self.status.pack(pady=(4, 0))
        ctk.CTkButton(self, text='Обновить модели', command=self.refresh).pack()
        self.think = ctk.CTkCheckBox(self, text='Отключать Think, если модель поддерживает')
        self.think.pack(padx=30, pady=(12, 0), anchor='w')
        self.note = ctk.CTkLabel(self, text='', width=420, wraplength=420)
        self.note.pack()
        buttons = ctk.CTkFrame(self, fg_color='transparent')
        buttons.pack(fill='x', padx=30, pady=12)
        ctk.CTkButton(buttons, text='Сохранить', width=110, command=self.save).pack(side='right')
        ctk.CTkButton(buttons, text='Отмена', width=90, command=self.close).pack(side='right', padx=6)
        self.url.trace_add('write', self.url_changed)
        initial = app.translator_engine if app.translator_engine in PROVIDERS else PROVIDERS[0]
        self.provider.set(initial)
        self.select_provider(initial)
        self.bind('<Escape>', lambda _: self.close())
        self.protocol('WM_DELETE_WINDOW', self.close)

    def stash(self):
        if self.active:
            name = self.model.get().strip()
            self.drafts[self.active] = dict(url=self.url.get().strip(),
                model='' if name == AUTO else name, disable_thinking=bool(self.think.get()))

    def select_provider(self, provider):
        self.stash()
        self.active = provider
        draft = self.drafts[provider]
        self.filling = True
        self.url.set(draft['url'])
        self.model.configure(values=[AUTO] + ([draft['model']] if draft['model'] else []))
        self.model.set(draft['model'] or AUTO)
        (self.think.select if draft.get('disable_thinking', True) else self.think.deselect)()
        self.filling = False
        try:
            self.endpoint = normalize_url(provider, draft['url'])
        except ValueError:
            self.endpoint = None
        self.refresh()

    def url_changed(self, *_):
        if self.filling:
            return
        self.ticket = None  # invalidate replies immediately, before debounce
        self.catalog = []
        self.update_thinking_note()
        try:
            endpoint = normalize_url(self.active, self.url.get())
        except ValueError:
            endpoint = None
        if endpoint and endpoint != self.endpoint:
            self.model.configure(values=[AUTO])
            self.model.set(AUTO)  # never carry a model identifier to a different server
            self.endpoint = endpoint
        if self.pending is not None:
            self.after_cancel(self.pending)
        self.status.configure(text='Адрес изменён; обновляю список…')
        self.pending = self.after(500, self.refresh)

    def refresh(self):
        if self.pending is not None:
            self.after_cancel(self.pending)
            self.pending = None
        ticket = object()
        self.ticket = ticket
        self.catalog = []
        self.update_thinking_note()
        try:
            url = normalize_url(self.active, self.url.get())
        except ValueError as error:
            self.status.configure(text=str(error))
            return
        provider = self.active
        self.status.configure(text='Получаю список моделей… Выбор сохранён.')
        def worker():
            try:
                models, error = list_models(provider, url), ''
            except Exception as exc:
                models, error = [], str(exc)
            self.app.commands.put(('llm_models', ticket, models, error))
        threading.Thread(target=worker, daemon=True).start()

    def apply_result(self, ticket, models, error):
        if ticket is not self.ticket:
            return
        if error:
            self.status.configure(text=f'{error}. Выбор модели сохранён.')
            return
        self.catalog = models
        current = self.model.get().strip() or AUTO
        values = [AUTO] + [m.name for m in models]
        missing = current != AUTO and current not in values
        if missing:
            values.append(current)
        self.model.configure(values=values)
        self.model.set(current)
        self.status.configure(text=('Выбранная модель не найдена на сервере. Выберите другую.'
                                    if missing else f'Доступно моделей для перевода: {len(models)}'))
        self.update_thinking_note()

    def update_thinking_note(self):
        name = self.model.get()
        model = next((m for m in self.catalog if m.name == name), None)
        if name == AUTO and self.catalog:
            model = self.catalog[0]
        self.note.configure(text=model.thinking_note if model else 'Think: возможности проверяются перед переводом')

    def save(self):
        self.stash()
        try:
            updated = {p: dict(d, url=normalize_url(p, d['url'])) for p, d in self.drafts.items()}
        except ValueError as error:
            self.status.configure(text=str(error))
            return
        self.app.llm_settings.update(updated)
        self.app.set_translator_engine(self.active)
        self.app.save_settings()
        if self.app.tray:
            self.app.tray.update_menu()
        self.close()

    def close(self):
        self.ticket = None
        if self.pending is not None:
            self.after_cancel(self.pending)
            self.pending = None
        self.app.llm_dialog = None
        self.destroy()
