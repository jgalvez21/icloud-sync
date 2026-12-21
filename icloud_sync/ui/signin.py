"""Signing in for the first time, and renewing. No terminal needed."""
from gi.repository import Adw, GLib, Gtk

def label(text, *classes, **props):
    widget = Gtk.Label(label=text, wrap=True, justify=Gtk.Justification.CENTER, **props)
    for c in classes:
        widget.add_css_class(c)
    return widget

def button(text, action, *classes):
    b = Gtk.Button(label=text, halign=Gtk.Align.CENTER)
    b.connect("clicked", lambda _: action())
    for c in classes:
        b.add_css_class(c)
    return b

class SignIn(Gtk.Box):
    def __init__(self, service, renew, finished):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=14, valign=Gtk.Align.CENTER, hexpand=True)
        self.add_css_class("sheet")
        self.service, self.renew, self.finished, self.active = service, renew, finished, False
        self.show_renew() if renew else self.show_form()

    def _page(self, icon, title, text):
        while child := self.get_first_child():
            self.remove(child)
        self.append(Gtk.Image(icon_name=icon, pixel_size=56, css_classes=["accent"]))
        self.append(label(title, "title-2"))
        if text:
            self.append(label(text, max_width_chars=44))
        self.problem = label("", "error", visible=False, max_width_chars=44)

    def _show_problem(self, message):
        self.problem.set_label(message)
        self.problem.set_visible(bool(message))

    def show_renew(self, problem=""):
        self._page("view-refresh-symbolic", "Renew your iCloud sign-in",
                   "Apple will send a code to your iPhone, iPad or Mac. Your password is already saved, "
                   "so the code is all you need.")
        self.append(self.problem)
        self._show_problem(problem)
        self.append(button("Send code", lambda: self._begin(), "suggested-action", "pill"))
        self.append(button("My password changed", self.show_form, "flat"))

    def show_form(self, problem=""):
        self._page("ics-cloud-symbolic", "Sign in to iCloud",
                   "Use your normal Apple Account password, not an app-specific one.")
        group = Adw.PreferencesGroup()
        self.apple_id = Adw.EntryRow(title="Apple ID (email or phone)", input_purpose=Gtk.InputPurpose.EMAIL)
        self.password = Adw.PasswordEntryRow(title="Password")
        for row in (self.apple_id, self.password):
            row.connect("entry-activated", lambda _: self._submit_form())
            row.connect("changed", lambda _: self._show_problem(""))
            group.add(row)
        self.append(group)
        self.append(self.problem)
        self._show_problem(problem)
        self.append(button("Sign in", self._submit_form, "suggested-action", "pill"))
        self.append(label("Your password is stored encrypted on this computer and used only to sign in to Apple.", "dim", "small", max_width_chars=48))
        self.apple_id.grab_focus()

    def _submit_form(self):
        apple_id, password = self.apple_id.get_text().strip(), self.password.get_text()
        if not apple_id or not password:
            return self._show_problem("Enter your Apple ID and password.")
        self._begin(apple_id, password)

    def _busy(self, text):
        self._page("ics-cloud-symbolic", text, "")
        self.append(Adw.Spinner(width_request=32, height_request=32, halign=Gtk.Align.CENTER))

    def _begin(self, *credentials):
        self.active = True
        again = self.show_form if credentials or not self.renew else self.show_renew
        self._busy("Contacting Apple")
        self.service.call("begin_sign_in", *credentials, done=lambda s: self._step(s, again),
                          failed=lambda message, _: self._failed(message, again))

    def _failed(self, message, again):
        self.active = False
        again(message)

    def _step(self, step, again):
        kind = step["kind"]
        if kind == "done":
            self.active = False
            self._page("ics-synced-symbolic", "You're signed in", "You'll get a reminder a week before this sign-in ends.")
            self.append(button("Continue", self.finished, "suggested-action", "pill"))
        elif kind == "failed":
            self._failed(step["message"], again)
        elif kind == "choose_phone":
            self._page("phone-symbolic", "Text me a code", step["message"])
            group = Adw.PreferencesGroup()
            for value, name in step["choices"]:
                row = Adw.ActionRow(title=GLib.markup_escape_text(name), activatable=True)
                row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
                row.connect("activated", lambda _r, v=value: self._answer(v, again))
                group.add(row)
            self.append(group)
        else:
            self._code(step, again)

    def _code(self, step, again):
        if step["kind"] != "error":
            self._sms = step["kind"] == "sms_code"
            self._prompt = step["message"]
        self._page("dialog-password-symbolic", "Enter your code", self._prompt)
        self.code = Gtk.Entry(max_length=6, input_purpose=Gtk.InputPurpose.DIGITS, halign=Gtk.Align.CENTER, width_chars=8, xalign=.5)
        self.code.add_css_class("code")
        self.code.update_property([Gtk.AccessibleProperty.LABEL], ["Verification code"])
        self.append(self.code)
        self.append(self.problem)
        if step["kind"] == "error":
            self._show_problem(step["message"])
        self.code.connect("changed", self._typed, again)
        if not self._sms:
            self.append(button("Text me a code instead", lambda: self._answer("sms", again), "flat"))
        self.code.grab_focus()

    def _typed(self, entry, again):
        text = entry.get_text()
        if len(text) == 6 and text.isdigit():
            GLib.idle_add(self._answer, text, again)     # after GTK has finished with this entry

    def _answer(self, text, again):
        self._busy("Checking" if text != "sms" else "Contacting Apple")
        self.service.call("answer", text, done=lambda s: self._step(s, again),
                          failed=lambda message, _: self._failed(message, again))
        return False

    def stop(self):
        if self.active:
            self.active = False
            self.service.call("cancel_sign_in")
