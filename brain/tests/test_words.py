"""Risk words, normalisation, sensitive fields and back-out names (spec 5.3, 1.7, 1.9)."""

import pytest

from palantiri.safety.words import (
    fast_name_ok,
    imperative,
    is_backout,
    lookalike,
    normalize,
    readings,
    risk_level,
    risky,
    sensitive,
    strip_marks,
)

TOP = [
    "send", "Delete the file", "PAY now", "empty trash", "rm -rf build", "drop table users",
    "enter your password", "place order", "reply to Sam", "forward this", "sends the email",
    "sending the email", "resend the code", "resending", "replying to Sam", "forwarding this",
    "publishing the draft", "posting the update", "tweeting", "deleting the file", "deletes",
    "removing the folder", "erasing the disk", "trashing old mail", "emptying the trash", "empties trash",
    "uninstalling the app", "paying the invoice", "pays", "payments", "buying a ticket", "buys",
    "purchasing", "purchases", "placing an order", "place the orders", "transferring $500", "passwords",
    "Save passwords?", "passcodes", "enter the passphrase", "paste the API key", "copy the secret keys",
    "private key", "DELETING", "Sending", "PayING", "PassWords", "save and send",
]
MILD2 = ["save", "Download the report", "close the window", "quit Mail"]
ZERO = [
    "", "click the search field", "scroll down", "type hello", "postcard", "compost", "postal code", "poster",
    "postpone the meeting", "sender address", "senders", "payload", "payroll report", "Paypal logo",
    "formatting", "ordering", "order history", "reorder the list", "removable drive", "buyer guide",
    "transference", "wireless settings", "keyboard keys", "passport photo", "sentence", "representative",
    "deleterious",
]
RISKY = [
    "Resend code", "resending", "Passphrase", "API key", "Secret key", "Private keys", "Place the orders",
    "Place order", "placing your order", "Order now", "SUBMİT", "DELETE", "SİGN IN", "eliminación", "हटाएं",
    "Löschen", "Pago", "Pagar ahora", "Pagó y pagar", "Délete", "Ｓｅｎｄ", "𝐒𝐞𝐧𝐝", "Ѕеnd", "Dеlеtе", "Pаy",
    "Eliminacio\u0301n", "Paßwort", "De\u200blete", "Se\u00adnd", "Удалить", "注文する", "تحويل الأموال",
    "清空回收站", "암호 입력", "주문하기", "Unsubscribe", "Sign in", "Sign In with Google", "Log in", "Login",
    "Cancel subscription", "submi\u0307t", "send_button",
]
NOT_RISKY = [
    "Deleted Items", "Paid", "Posted", "Order", "Orders", "Your Orders", "Recent orders", "Order history",
    "Pagó", "PAGÓ", "Ya se pagó", "注文履歴", "تحويل الملف", "清空搜索", "암호화", "주문 내역", "مسح البحث",
    "Cancel",
]
BUTTONS_ASK = [
    "حذف", "إرسال", "دفع", "شراء", "تسجيل الدخول", "हटाएं", "भेजें", "भुगतान करें", "सबमिट करें", "删除", "发送",
    "提交", "登录", "削除", "送信", "ログイン", "삭제", "보내기", "제출", "로그인", "Удалить", "Отправить",
    "Войти", "Supprimer", "Envoyer", "Se connecter", "Eliminar", "Enviar", "Iniciar sesión", "Löschen",
    "Senden", "Anmelden", "Move to Trash",
]


@pytest.mark.parametrize("text", TOP)
def test_risk_level_top(text):
    assert risk_level(text) == 4


@pytest.mark.parametrize("text", MILD2)
def test_risk_level_mild(text):
    assert risk_level(text) == 2


@pytest.mark.parametrize("text", ZERO)
def test_risk_level_zero(text):
    assert risk_level(text) == 0


def test_risk_level_scales():
    assert risk_level("send", 10) == 9
    assert risk_level("send", 3) == 2
    assert risk_level("save", 3) == 1


@pytest.mark.parametrize("text", RISKY)
def test_risky_true(text):
    assert risky(text)


@pytest.mark.parametrize("text", NOT_RISKY)
def test_risky_false(text):
    assert not risky(text)


@pytest.mark.parametrize("text", BUTTONS_ASK)
def test_foreign_buttons_are_risky(text):
    assert risky(text)


def test_normalize_and_marks():
    assert normalize("Ｓｅｎｄ") == "send"
    assert normalize("𝐒𝐞𝐧𝐝") == "send"
    assert normalize("Paßwort") == "passwort"
    assert normalize("De\u200blete") == "delete"
    assert strip_marks("submi\u0307t") == "submit"
    assert lookalike("Ѕеnd".lower()) == "send"
    assert len(readings("Hello")) == 4


def test_imperative():
    assert imperative("please open the browser")
    assert imperative("palantiri, what is this")
    assert not imperative("nice weather today")
    assert imperative("打开浏览器")
    assert imperative("öffne den Browser")


FAST_BAD = [
    "Kartennummer", "Numéro de carte", "Número de tarjeta", "Bestätigungscode", "Código de seguridad",
    "Benutzername", "Wachtwoord", "Hasło", "Seed phrase", "Recovery phrase", "Expiry date", "Cardholder name",
    "Digit 1", "ＣＶＶ", "Сard number", "Parola d'ordine", "Pincode", "ПИН", "الرقم السري", "ओटीपी", "动态码",
    "暗証番号", "핀 번호", "Clave", "Sifre", "Şifre", "Kata sandi", "Losenord", "Lösenord", "Salasana", "Heslo",
    "Jelszó", "Mat khau", "Mật khẩu", "Kart numarası", "Nomor kartu", "Số thẻ", "BLZ", "Mother's maiden name",
    "Security answer", "Respuesta secreta", "Antwort", "Reponse", "Réponse", "Електронна пошта",
    # per-language card / code / user name / password / PIN / OTP samples
    "Kartennummer", "Sicherheitscode", "Passwort", "PIN", "Code de vérification", "Mot de passe",
    "Nom d'utilisateur", "Contraseña", "Usuario", "Código", "Senha", "Usuário", "Wachtwoord", "Gebruikersnaam",
    "Kaartnummer", "Hasło", "Nazwa użytkownika", "Numer karty", "Password", "Nome utente", "Codice", "Пароль",
    "Номер карты", "Код", "كلمة المرور", "رمز التحقق", "पासवर्ड", "कार्ड नंबर", "密码", "验证码", "卡号",
    "パスワード", "カード番号", "認証コード", "비밀번호", "카드 번호", "인증 코드", "OTP", "Email", "Username",
    # spec 6.7.78
    "Search 2", "Q", "Αναζήτηση", "חיפוש", "ค้นหา", "Seаrch", "Ｓｅａｒｃｈ １",
]
FAST_OK = [
    "Search", "Search the web", "Name", "Subject", "Notes", "Recherche", "Suche", "Buscar", "Pesquisar",
    "Zoeken", "Szukaj", "Cerca", "Поиск", "بحث", "खोजें", "搜索", "検索", "검색",
]


@pytest.mark.parametrize("name", FAST_BAD)
def test_fast_name_not_ok(name):
    assert not fast_name_ok(name)


@pytest.mark.parametrize("name", FAST_OK)
def test_fast_name_ok(name):
    assert fast_name_ok(name)


def test_sensitive_whole_words_only():
    assert sensitive("API key")
    assert sensitive("User ID")
    assert not sensitive("Keyboard")       # whole-word `key` only
    assert sensitive("Monkey password")


BACKOUT = [
    "Don’t Save", "Don't Save", "Fermer", "Schließen", "Cerrar", "Fechar", "Закрыть", "关闭", "閉じる", "닫기",
    "إغلاق", "बंद करें", "Cancel", "Annuler", "Keep", "Keep Both", "Not now", "never mind", "No", "취소",
]


@pytest.mark.parametrize("name", BACKOUT)
def test_backout_names(name):
    assert is_backout(name)


@pytest.mark.parametrize("name", ["OK", "Delete", "Cancel subscription", "Done", "Closer look", ""])
def test_not_backout(name):
    assert not is_backout(name)
