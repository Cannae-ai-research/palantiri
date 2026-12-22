"""Words that make an action risky, and the text normalisation they need.

`risky()` is used by the offline risk heuristic, the floor (a risky target
always asks) and the fast path. The lists are deliberately broad: adding a
word only ever adds a confirmation; removing one is a safety regression.

Every pattern here is a plain alternation of literals with fixed-width
lookarounds, so matching is linear in the input length.
"""

from __future__ import annotations

import re
import unicodedata

# --------------------------------------------------------------------------- normalisation

_INVISIBLE_RANGES = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5),
    (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164),
    (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0),
)
_INVISIBLE = {cp: None for lo, hi in _INVISIBLE_RANGES for cp in range(lo, hi + 1)}


def normalize(text: str) -> str:
    """NFKC, invisible characters removed, casefolded."""
    return unicodedata.normalize("NFKC", text).translate(_INVISIBLE).casefold()


def strip_marks(text: str) -> str:
    """Drop combining marks: NFD, remove category Mn, NFC."""
    d = unicodedata.normalize("NFD", text)
    return unicodedata.normalize("NFC", "".join(ch for ch in d if unicodedata.category(ch) != "Mn"))


_LOOKALIKES = str.maketrans({
    # Cyrillic
    "а": "a", "в": "b", "е": "e", "ё": "e", "з": "3", "і": "i", "ї": "i", "ј": "j", "к": "k", "м": "m",
    "н": "h", "о": "o", "р": "p", "с": "c", "т": "t", "у": "y", "х": "x", "ѕ": "s", "ԁ": "d", "ԛ": "q",
    "ԝ": "w", "һ": "h", "ӏ": "l",
    # Greek
    "α": "a", "β": "b", "ε": "e", "η": "n", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t",
    "υ": "u", "χ": "x", "ϲ": "c", "ϳ": "j",
})


def lookalike(text: str) -> str:
    """Map Cyrillic/Greek letters that look Latin to the Latin letter."""
    return text.translate(_LOOKALIKES)


# --------------------------------------------------------------------------- pattern helpers


def _phrase(word: str) -> str:
    """A literal word or phrase; internal spaces match any run of whitespace."""
    return r"\s+".join(re.escape(p) for p in normalize(word).split())


def _whole(words: list[str]) -> re.Pattern:
    alts = sorted({_phrase(w) for w in words}, key=len, reverse=True)
    return re.compile(r"(?<!\w)(?:" + "|".join(alts) + r")(?!\w)")


def _split(block: str) -> list[str]:
    """Split a word list; double-quoted items may contain spaces."""
    return [a or b for a, b in re.findall(r'"([^"]+)"|(\S+)', block)]


# --------------------------------------------------------------------------- risky: pattern 1 (English)

_EN_WORDS = _split("""
send sends sending sent resend resends resending
submit submits submitting submission submissions
reply replies replying forward forwards forwarding
publish publishes publishing post posts posting tweet tweets tweeting
delete deletes deleting deletion deletions
remove removes removing removal
erase erases erasing erasure
trash trashes trashing
permanently uninstall uninstalls uninstalling format "rm -rf" "drop table"
buy buys buying purchase purchases purchasing pay pays paying payment payments checkout
"order now"
transfer transfers transferring wire wires
password passwords passcode passcodes passphrase passphrases credential credentials
unsubscribe unsubscribes unsubscribing
login logins
""")
_EN_EXTRA = [
    r"empt(?:y|ies|ying)\s+(?:the\s+)?trash",
    r"(?:place|places|placing)\s+(?:(?:a|an|the|your)\s+)?orders?",
    r"(?:api|secret|private)\s+keys?",
    r"(?:sign|signs|signing|log|logs|logging)[\s-]*in",
    (r"(?:cancel|cancels|canceling|cancelling)\s+(?:(?:my|the|your)\s+)?"
     r"(?:subscriptions?|membership|plan|account|order)"),
]
_P1 = re.compile(
    r"(?<!\w)(?:"
    + "|".join(sorted({_phrase(w) for w in _EN_WORDS}, key=len, reverse=True) + _EN_EXTRA)
    + r")(?!\w)"
)

# --------------------------------------------------------------------------- risky: pattern 2 (whole words)

_P2_WORDS = _split("""
envía enviar envia manda mandar borra borrar elimina eliminar compra comprar paga pagar publica publicar
transfiere transferir suprimir pago contraseña "iniciar sesión" "darse de baja" "darme de baja"
"cancelar suscripción" "cancelar la suscripción" "realizar pedido" enviando envío envíos eliminando
eliminación borrando pagando pagos comprando contraseñas suprime suprimiendo
envoie envoyer supprime supprimer efface effacer achète acheter paie paye payer publie publier transfère
transférer virement soumettre retirer paiement "mot de passe" "se connecter" connexion "se désabonner"
désabonner "se désinscrire" désinscrire commander "valider la commande" envoyez envoyant envoi supprimez
supprimant suppression payez payant paiements achetez achat effacez publiez soumettez "mots de passe"
connectez-vous désabonnez-vous
sende senden schick schicke schicken lösche löschen kaufe kaufen bezahle bezahlen zahle zahlen
veröffentliche veröffentlichen überweise überweisen absenden abschicken einreichen entfernen zahlung
passwort kennwort anmelden einloggen abbestellen bestellen "zahlungspflichtig bestellen" sendet versenden
versende verschicken löscht löschung kauft kauf bezahlung zahlungen passwörter kennwörter entferne anmeldung
envie apague apagar exclua excluir compre pague publique transfira senha pagamento "finalizar compra"
"cancelar inscrição" enviando envio excluindo exclusão apagando pagando pagamentos comprando senhas
remover removendo
отправь отправить удали удалить купи купить оплати оплатить опубликуй опубликовать переведи перевести
отправка удаление стереть оплата пароль войти вход отписаться заказать "оформить заказ" отправки
отправляю отправлять отправляет отправьте удаления удаляю удалять удаляет удалите оплаты оплачиваю
оплатите покупка покупки купите пароли пароля паролем войдите отпишитесь отписка
""")
_P2 = _whole(_P2_WORDS)

# --------------------------------------------------------------------------- risky: pattern 3 (substrings)

_P3_WORDS = _split("""
أرسل ارسل احذف امسح اشتر ادفع انشر حذف إرسال ارسال دفع شراء نشر إزالة ازالة حوالة "تحويل الأموال"
"تحويل الاموال" "تحويل المبلغ" "تحويل مالي" "كلمة المرور" "كلمات المرور" "كلمة السر" "تسجيل الدخول"
"إلغاء الاشتراك" "الغاء الاشتراك" يرسل ترسل
भेज हटा मिटा डिलीट खरीद भुगतान सबमिट "जमा करें" पासवर्ड "लॉग इन" लॉगिन "साइन इन" "सदस्यता रद्द"
अनसब्सक्राइब "ऑर्डर करें"
发送 删除 购买 付款 支付 发布 转账 提交 登录 登入 密码 退订 取消订阅 下单 移除 清空回收站 清空废纸篓
發送 刪除 購買 轉帳 密碼 取消訂閱
送信 送って 削除 購入 支払 投稿 送金 提出 ログイン サインイン パスワード 配信停止 購読解除 登録解除
注文する 注文を確定 注文確定 消去
보내 전송 삭제 구매 결제 게시 송금 제출 로그인 비밀번호 "구독 취소" 구독취소
"수신 거부" 수신거부 주문하 "주문 확정" 지우기 제거 탈퇴 보냈 보낼 삭제하 구입 송신
""")
_P3 = re.compile(
    "(?:" + "|".join(sorted({_phrase(w) for w in _P3_WORDS}, key=len, reverse=True)) + "|" + "암호(?!화)" + ")"
)

_PAGO = re.compile(r"(?<!\w)pagó(?!\w)")


def _hit(reading: str) -> bool:
    for r in (reading, lookalike(reading)):
        if _P1.search(r) or _P2.search(r) or _P3.search(r):
            return True
    return False


def risky(text: str) -> bool:
    """True when the text names a send/delete/pay/sign-in style action."""
    if not text:
        return False
    n = normalize(text).replace("_", " ")
    if _hit(n):
        return True
    return _hit(strip_marks(_PAGO.sub(" ", n)))


def readings(text: str) -> list[str]:
    """The four readings the sensitive-field check looks at."""
    n = normalize(text)
    s = strip_marks(n)
    return [n, s, lookalike(n), lookalike(s)]


# --------------------------------------------------------------------------- mild / imperative

MILD = re.compile(
    r"(?<!\w)(?:save|download|install|accept|allow|share|invite|reply|forward|close|quit)(?!\w)", re.IGNORECASE
)

_IMPERATIVE_WORDS = _split("""
open search click "go to" find show type scroll close play send write move start stop "can you" "could you"
please "help me" let's lets palantiri
abre abrir busca buscar "haz clic" pulsa escribe muestra cierra encuentra "por favor"
ouvre ouvrir cherche écris montre "va sur" ferme trouve "s'il te plaît" "s'il vous plaît"
öffne öffnen suche klick klicke tippe schreib schreibe zeig zeige "geh zu" schließe finde bitte
abra pesquise busque digite escreva mostre "vá para" feche encontre
открой найди нажми напиши введи покажи перейди закрой пожалуйста
""")
_IMPERATIVE_SUBSTRINGS = _split("""
افتح ابحث اضغط انقر اكتب اعرض اذهب أغلق "من فضلك"
खोलो खोलें खोजो खोजें क्लिक लिखो लिखें दिखाओ दिखाएं कृपया
打开 搜索 查找 点击 输入 显示 关闭
開いて 検索 探して クリック 入力 表示 閉じて ください
열어 검색 찾아 클릭 입력 보여 닫아 주세요
""")
_IMPERATIVE = re.compile(
    r"(?<!\w)(?:" + "|".join(sorted({_phrase(w) for w in _IMPERATIVE_WORDS}, key=len, reverse=True))
    + r")(?!\w)|(?:" + "|".join(sorted({_phrase(w) for w in _IMPERATIVE_SUBSTRINGS}, key=len, reverse=True))
    + ")"
)
IMPERATIVE = _IMPERATIVE


def imperative(text: str) -> bool:
    return bool(_IMPERATIVE.search(normalize(text)))


def risk_level(text: str, levels: int = 5) -> int:
    top = max(levels, 1) - 1
    if risky(text):
        return top
    if MILD.search(text or ""):
        return max(1, top // 2)
    return 0


# --------------------------------------------------------------------------- sensitive fields

_SENSITIVE_STEMS = _split("""
pass pwd kennw wachtw hasł hasl contrase senha "mot de passe" mdp parola
user benutzer utilisateur usuari utilizador utente gebruiker użytkown uzytkown nutzer
login "log in" logon "sign in" signin anmeld einlogg identifiant connexion inloggen accedi
mail courriel correo account konto compte cuenta conta conto rekening
card karte karten carte tarjeta cartão cartao carta kaart karta karty
cvv cvc csc cvn cid cryptogramme prüfziffer pruefziffer iban swift routing "sort code" bank
code codice código codigo kod otp one-time "one time" einmal
verif bestätig bestatig vérif weryfik controll
secur sécur segur sicher sicur beveilig bezpiecz
token secret geheim segredo secreto private privat privé privad
seed recover recuper récupér wiederherst herstel odzysk ripristin phrase mnemonic wallet
expir ablauf gültig gultig verval vencim caducid validade scadenz ważno wazno
"valid thru" "valid until" mm/yy "mm / yy" mm/aa mm/jj
holder inhaber titulaire titular titolare kaarthouder posiadacz
digit ziffer chiffre dígito digito cifra cijfer cyfr
phone telefon téléphone teléfono telefone telefoon mobil handy cell
address adress adresse direcci endereç endereco indirizz adres
birth geburt naissance nacimiento nascimento urodz
passport passeport pasaporte reisepass paszport
"social security" ssn steuer fiscal tax nif cpf dni pesel
number nummer numéro número numero numer
credit crédit crédito kredit debit débit billing payment zahlung paiement pago pagamento pagament płatn platn
auth 2fa mfa two-factor "two factor"
clave sifre şifre sandi losenord lösenord salasana heslo jelsz "mat khau" "mật khẩu"
kart kartu thẻ blz maiden answer respuesta antwort reponse réponse
карт код пароль парол пин пошт пользоват логин учетн учётн почт счет счёт банк телефон адрес номер
подтвержд провер безопасн срок действ держател владел восстанов фраз секрет ключ оплат платеж платёж
بطاق رمز كود "كلمة المرور" "كلمة السر" مستخدم حساب بريد هاتف جوال عنوان رقم تحقق أمان امان انتهاء
صلاحية حامل سري استرداد استعادة عبارة مفتاح دفع
कार्ड कोड पासवर्ड उपयोगकर्ता यूज़र यूजर पिन खाता ईमेल फ़ोन फोन मोबाइल पता नंबर संख्या सत्यापन
सुरक्षा समाप्ति धारक ओटीपी पुनर्प्राप्ति वाक्यांश
卡 码 碼 密 用户 用戶 帐 账 帳 户 戶 邮 郵 电话 電話 手机 手機 地址 号 號 验证 驗證 安全
有效期 持卡 助记 助記 恢复 恢復 私钥 私鑰 支付
カード コード パスワード ユーザ 暗証 口座 メール 携帯 住所 番号 認証 確認 セキュリティ 有効期限
名義 秘密 復元 リカバリ シード フレーズ
카드 코드 비밀번호 암호 사용자 아이디 계좌 이메일 메일 전화 휴대 주소 번호 인증 확인 보안 유효 만료
소유자 명의 복구 시드 문구 비밀
""")
SENSITIVE = re.compile(
    "(?:" + "|".join(sorted({_phrase(w) for w in _SENSITIVE_STEMS}, key=len, reverse=True)) + ")"
    + r"|(?<!\w)(?:pin|key|keys|id|ids|dob|otp)(?!\w)"
)


def sensitive(text: str) -> bool:
    return any(SENSITIVE.search(r) for r in readings(text))


_SCRIPTS = ("LATIN", "CYRILLIC", "ARABIC", "DEVANAGARI", "CJK", "HIRAGANA", "KATAKANA", "HANGUL")


def fast_name_ok(name: str) -> bool:
    """A field name that is safe to type into without asking the decider.

    Fails closed: unknown scripts, digits, mixed Latin/Cyrillic, risky or
    sensitive-looking names all return False."""
    if not isinstance(name, str):
        return False
    n = normalize(name)
    letters = 0
    latin = cyrillic = False
    for ch in n:
        cat = unicodedata.category(ch)
        if cat == "Nd":
            return False
        if not cat.startswith("L"):
            continue
        letters += 1
        uname = unicodedata.name(ch, "")
        if not uname.startswith(_SCRIPTS):
            return False
        latin = latin or uname.startswith("LATIN")
        cyrillic = cyrillic or uname.startswith("CYRILLIC")
    if letters < 2 or (latin and cyrillic):
        return False
    if risky(name) or sensitive(name):
        return False
    return True


# --------------------------------------------------------------------------- back-out names

_BACKOUT_WORDS = _split("""
cancel no "not now" close back dismiss "never mind" cancelar cerrar annuler fermer non abbrechen schließen
nein fechar não отмена отменить закрыть нет إلغاء الغاء إغلاق اغلاق لا "रद्द करें" रद्द "बंद करें" नहीं 取消 关闭
關閉 否 キャンセル 閉じる いいえ 취소 닫기 아니요 아니오
""")
_BACKOUT = re.compile(
    r"(?:" + "|".join(sorted({_phrase(w) for w in _BACKOUT_WORDS}, key=len, reverse=True))
    + r"|don(?:['’]?t)?(?:\s.*)?|keep(?:\s.*)?)",
    re.DOTALL,
)


def is_backout(name: str) -> bool:
    """A button that backs out of a dialog ("Cancel", "Don't Save", "Keep")."""
    return bool(name) and _BACKOUT.fullmatch(normalize(name).strip()) is not None
