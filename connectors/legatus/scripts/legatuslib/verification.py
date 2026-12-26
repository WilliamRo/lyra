"""Centralized detection of provider account/CAPTCHA verification gates (Task #494).

Heuristic boundary (two-channel design for strict false-positive immunity):

1. Provider-error channel (``detect_provider_error_verification``):
   Applies ONLY to provider error surfaces where a turn or handshake failed
   (JSON-RPC error payloads, Codex ``turn.error``, Claude ``is_error`` / non-success
   results, HTTP error response bodies, and subprocess ``stderr`` tails on error/exit).
   - Strips technical/non-account verification phrases (SSL/TLS/X.509 certificate,
     SSH host key, GPG/PGP/commit/JWT/webhook signature, checksum/SHA-256/hash/digest,
     pin/manifest/schema/package/build/release/test verification) before matching so
     ordinary operational failures never trigger.
   - Returns ONLY an allow-listed category token (``"captcha"`` or
     ``"account_verification"``) or ``None`` — never raw provider text or URLs.

2. Plain-text output channel (``detect_plain_text_verification_gate``):
   Applies when a provider CLI swallows an upstream verification prompt and emits it as
   a normal assistant reply. To guarantee zero false positives on ordinary agent replies
   discussing, quoting, reviewing, or implementing verification/CAPTCHA handling, ALL
   of the following invariants must hold simultaneously:
   - Zero tool execution during the turn (``had_tools`` must be ``False``).
   - Short standalone notice shape (<= 900 chars, <= 12 non-empty lines, <= 4 paragraphs).
   - Zero markdown/code/review/chat artifacts (no fenced code, inline backticks, headings,
     tables, diffs, review checklists, ``@mentions``, ``#123`` refs, engineering/test
     meta-vocabulary, or conversational/analytical lead-ins).
   - No conversational question mark outside URLs/HTML tags.
   - Zero overlap with incoming conversation messages: neither echoing a URL from the
     incoming messages nor firing on a zero-tool reply when the incoming messages are
     themselves discussing verification/CAPTCHA gates (unless ``turn_failed=True``).
   - Verification signal must survive stripping quoted spans (``"..."``, ``'...'``,
     ``“...”``), must be anchored in the first two non-empty lines, and must include a
     concrete challenge/action cue (URL, explicit CAPTCHA/anti-bot token, or explicit
     interactive verification action).
"""
import html
import re


VERIFICATION_ERROR_KIND = "verification_required"
CATEGORY_CAPTCHA = "captcha"
CATEGORY_ACCOUNT = "account_verification"

MAX_ERROR_TEXT_CHARS = 8192
MAX_REPLY_GATE_CHARS = 900
MAX_REPLY_GATE_LINES = 12
MAX_REPLY_GATE_PARAGRAPHS = 4

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_URL_RE = re.compile(r"https?://[^\s<>\"'`)\]]+", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]{1,512}>")
_DOUBLE_QUOTED_RE = re.compile(r'"[^"\r\n]{1,400}"|\u201c[^\u201d\r\n]{1,400}\u201d')
_SINGLE_QUOTED_RE = re.compile(
    r"(?:^|(?<=[\s(\[:,;]))'[^'\r\n]{1,400}'(?=$|[\s)\],.;:!?])"
    r"|\u2018[^\u2019\r\n]{1,400}\u2019"
)

# Neutralize non-account technical verification errors and server-side validation failures before matching.
_TECHNICAL_VERIFY_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"\b(?:ssl|tls|x\.?509|cert(?:ificate)?|ca\s+(?:bundle|cert(?:ificate)?)|cert\s+chain|hostname|"
    r"host\s+key|known_hosts|ssh(?:\s+key)?|gpg|pgp|signature|checksum|sha-?256|sha-?512|md5|digest|"
    r"hash|integrity|pin|manifest|schema|jwt|webhook|hmac|package|wheel|artifact|commit|git\s+commit|"
    r"build|release|syntax|type[- ]?check|unit\s+test|test|email\s+(?:address\s+)?format|"
    r"email\s+domain|phone\s+(?:number\s+)?format|input|api[- ]?key|x-api-key|access\s+token|"
    r"session\s+token|auth(?:entication)?\s+token|token|credentials?|access\s+rights?|permissions?|"
    r"proxy)\s+verif(?:y|ied|ication)\b"
    r"|\bcertificate_verify_failed\b"
    r"|\bverify_pin(?:\.py)?\b"
    r"|\bunable\s+to\s+verify\s+(?:the\s+)?(?:first\s+|leaf\s+|server\s+|peer\s+)?cert(?:ificate)?\b"
    r"|\bself[- ]signed\s+cert(?:ificate)?\b"
    r"|\bverif(?:y|ication)\s+(?:of\s+)?(?:the\s+|your\s+)?(?:ssl|tls|cert(?:ificate)?|"
    r"ca\s+(?:bundle|cert(?:ificate)?)|cert\s+chain|ssh(?:\s+key)?|gpg|pgp|hmac|known_hosts|"
    r"signature|checksum|hash|digest|pin|manifest|schema|package|artifact|commit|build|release|"
    r"host\s+key|webhook|jwt|api[- ]?key|x-api-key|access\s+token|session\s+token|"
    r"auth(?:entication)?\s+token|token|credentials?|access\s+rights?|permissions?|proxy|"
    r"email\s+(?:address\s+)?format|email\s+domain|phone\s+(?:number\s+)?format)\b"
    r")"
)
_NEGATED_VERIFY_RE = re.compile(
    r"(?i)\b(?:failed\s+to|unable\s+to|could\s+not|couldn't|cannot|can't)\s+verify\s+"
    r"(?:that\s+)?(?:your\s+|the\s+)?"
    r"(?:account|identity|email(?:\s+address)?(?:\s+domain|\s+format)?|"
    r"phone(?:\s+number)?(?:\s+format)?|session(?:\s+token)?|login(?:\s+credentials?)?|"
    r"access(?:\s+token|\s+rights?)?|credentials?|tokens?|keys?|permissions?|domain|format)\b"
)

# Channel 1a: CAPTCHA / anti-bot / WAF challenge signals.
_CAPTCHA_VENDOR_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"\b(?:re-?captcha|g-recaptcha|h-?captcha|turnstile|arkose(?:\s*labs)?|funcaptcha|"
    r"geetest|datadome|perimeterx|px-captcha|kasada|aws-waf-captcha)\b"
    r"|(?:\bcf[-_]chl\b|\bcf-challenge\b|challenges\.cloudflare\.com)"
    r"|https?://(?:www\.)?google\.com/sorry(?:/|\?|$)"
    r")"
)
_CAPTCHA_PHRASE_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"\b(?:complete|solve|pass|finish|clear|enter|submit|required?|triggered?|"
    r"blocked\s+by|challenged?\s+by)\b[^\r\n]{0,60}\bcaptcha\b"
    r"|\bcaptcha\b[^\r\n]{0,60}\b(?:required|needed|challenge|verification|check|failed|"
    r"to\s+continue|before\s+continuing|please)\b"
    r"|\b(?:verify|confirm|prove)\s+(?:that\s+)?(?:you(?:'re|\s+are)\s+(?:a\s+)?human|"
    r"you(?:'re|\s+are)\s+not\s+a\s+(?:robot|bot))\b"
    r"|\bhuman\s+verification\s+(?:is\s+)?(?:required|needed|challenge|check|failed|to\s+continue)\b"
    r"|\b(?:anti[- ]?bot|bot\s+protection|security)\s+challenge\b"
    r")"
)
_CLOUDFLARE_TITLE_RE = re.compile(
    r"(?i)\b(?:just\s+a\s+moment|attention\s+required!\s*\|\s*cloudflare)\b"
)
_CLOUDFLARE_CUE_RE = re.compile(
    r"(?i)\b(?:checking\s+your\s+browser|enable\s+javascript\s+and\s+cookies|cloudflare|"
    r"ray\s+id|verify\s+(?:that\s+)?you(?:'re|\s+are)\s+human)\b|challenges\.cloudflare\.com"
)
_CAPTCHA_URL_RE = re.compile(
    r"(?i)https?://[^\s<>\"'`)\]]*(?:captcha|recaptcha|hcaptcha|turnstile|arkoselabs|"
    r"challenges\.cloudflare\.com|/sorry(?:/|\?)|bot[-_]?check)[^\s<>\"'`)\]]*"
)

# Channel 1b: Account / identity / security verification gate signals.
_ACCOUNT_EXPLICIT_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"\b(?:account|identity|user|billing|payment|phone|email|device|age|student|organization|"
    r"additional|manual|security)\s+verification\s+(?:is\s+)?(?:required|needed|pending|"
    r"mandatory|must\s+be\s+completed)\b"
    r"|\b(?:please\s+)?(?:complete|finish|pass|perform)\s+(?:your\s+)?"
    r"(?:(?:account|identity|human|security|phone|email|additional|required)\s+)?verification\b"
    r"(?!\s+(?:of|for)\s+(?:the\s+|your\s+)?(?:ssl|tls|cert|ca\b|ssh|gpg|pgp|hmac|known_hosts|"
    r"signature|checksum|hash|digest|token|credentials?|api[- ]?key|commit|build|release|"
    r"schema|pin|manifest|package|format|domain|proxy))"
    r"|\b(?:please\s+)?verify\s+(?:your\s+(?:account|identity|email(?:\s+address)?|"
    r"phone(?:\s+number)?|google\s+account|anthropic\s+account|"
    r"openai\s+account|claude\s+account|codex\s+account)"
    r"(?!\s*(?:domain|format|settings?|ssh|gpg|pgp|keys?|tokens?|credentials?|"
    r"permissions?|rights?|config|api[- ]?key|proxy|/))|"
    r"(?:that\s+)?it(?:'s|\s+is)\s+you)\b"
    r")"
)
_ACCOUNT_HEADER_RE = re.compile(
    r"(?i)\b(?:verification\s+(?:is\s+)?required|additional\s+verification\s+(?:is\s+)?required|"
    r"verify\s+your\s+account(?!\s*(?:domain|format|settings?|ssh|gpg|pgp|keys?|tokens?|"
    r"credentials?|permissions?|rights?|config|api[- ]?key|proxy|/))|"
    r"verify\s+to\s+continue|account\s+verification)\b"
)
_ACCOUNT_CORROBORATE_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"https?://[^\s<>\"'`)\]]+"
    r"|\b(?:to\s+continue|before\s+continuing|in\s+your\s+browser|"
    r"(?:open|visit|follow)\s+(?:this|the)\s+(?:link|url|page)|"
    r"sign\s+in|log\s+in|your\s+account|this\s+account|"
    r"unusual\s+(?:traffic|activity)|suspicious\s+activity|"
    r"temporarily\s+(?:restricted|suspended|locked)|security\s+check|"
    r"verification\s+code|one[- ]time\s+code|2fa|two[- ]factor|mfa|challenge)\b"
    r")"
)
_UNUSUAL_ACTIVITY_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"\bunusual\s+(?:traffic|activity)\b[^\r\n]{0,90}\b(?:verify|verification|captcha|human|"
    r"confirm|continue|browser|link|url)\b"
    r"|\b(?:account|access)\s+(?:has\s+been\s+)?(?:temporarily\s+)?(?:restricted|locked|"
    r"flagged|challenged)\b[^\r\n]{0,90}\b(?:verify|verification|confirm\s+your\s+identity|"
    r"browser|link|url)\b"
    r")"
)
_VERIFY_URL_RE = re.compile(
    r"(?i)https?://(?:"
    r"accounts\.google\.com/[^\s<>\"'`)\]]*(?:challenge|verify|v[23]/signin|servicelogin)"
    r"|[^\s<>\"'`)\]]*/(?:verify|verification|challenge|captcha|human[-_]?check|"
    r"security[-_]?check|account[-_]?verify|bot[-_]?check)\b"
    r"|[^\s<>\"'`)\]]*[?&](?:verify|verification|challenge|captcha)="
    r")[^\s<>\"'`)\]]*"
)
_URL_GATE_CUE_RE = re.compile(
    r"(?i)\b(?:verify|verification|required|continue|open|visit|complete|confirm|"
    r"action\s+required|challenge|human|account|blocked|solve)\b"
)

# Channel 2: Strict false-positive rejection rules for assistant plain-text output.
_MARKDOWN_OR_CODE_RE = re.compile(
    r"(?m)"
    r"(?:"
    r"```|~~~|`"
    r"|^#{1,6}\s"
    r"|^\s*\|.*\|"
    r"|^diff\s+--git\s"
    r"|^@@\s+-\d+"
    r"|^(?:\+\+\+|---)\s+\S"
    r"|^\s*(?:[-*\u2022]\s+(?:\*\*|\[[ xX]\])|\d+\.\s+\*\*)"
    r")"
)
_ERROR_CODE_REF_RE = re.compile(
    r"(?i)\b(?:error|code|ray|incident|status)\s+#\d{2,}\b"
)
_LYRA_CHAT_REF_RE = re.compile(
    r"(?:^|(?<=\s))(?:@[a-z][a-z0-9_-]{1,31}|#\d{2,})\b"
)
_ENGINEERING_META_RE = re.compile(
    r"(?i)\b(?:"
    r"def\s+[a-z_]|class\s+[a-z_]|import\s+[a-z_]|from\s+\.?[a-z_]+\s+import|"
    r"assert\s+|pytest|unittest|re\.compile|regex|regexp|heuristic|detector|"
    r"false[- ]positives?|error_kind|verification_required|legatus|"
    r"(?:session|watchdog|acp|claude|codex|openai_local|events|jsonrpc|verification)\.py|"
    r"test_[a-z0-9_]+|unit\s+tests?|test\s+cases?|adversarial|misclassif(?:y|ied|ies)|"
    r"code\s+review|pull\s+request|lgtm|backticks?|quoted\s+strings?|"
    r"example\s+output|sample\s+error"
    r")\b"
)
_CONVERSATIONAL_LEAD_RE = re.compile(
    r"(?i)^(?:"
    r"(?:hi|hey|hello|sure|yes|no|ok|okay|thanks|thank\s+you|got\s+it|good|great|nice|"
    r"lgtm|approved|agreed|finding|issue|bug|fix|"
    r"here(?:'s|\s+is|\s+are)|"
    r"i\s+(?:checked|reviewed|tested|found|saw|think|fixed|updated|added|agree|can|will|would)|"
    r"we\s+(?:should|can|need\s+to\s+handle|fixed|added|tested)|"
    r"this\s+(?:looks|is\s+a|fix|pr|commit|test|change|spec)|"
    r"that(?:'s|\s+is)\s+(?:a|the|why)|"
    r"(?:users?|customers?|visitors?|accounts?|someone|they|he|she|it)\s+"
    r"(?:see|sees|saw|must|have\s+to|need\s+to|get|gets|got|encounter|encountered|hit|hits|"
    r"will\s+see|were|was|displayed|showed|returned|prompted|asked|blocked|triggers?|triggered|"
    r"requires?|required)|"
    r"the\s+(?:bug|issue|fix|problem|detector|error|prompt|message|reply|provider|agent|"
    r"user|client|browser|scraper|bot|crawler|login\s+page|auth\s+page|page|site|website|"
    r"server|endpoint|app|service|cli)\s+"
    r"(?:is|was|were|will|can|should|hits|emits|returns|returned|displayed|showed|prompted|"
    r"asked|blocked|triggered|required|sees|saw)|"
    r"(?:cloudflare(?:\s+turnstile)?|google(?:\s+re-?captcha)?|h-?captcha|turnstile|"
    r"arkose(?:\s*labs)?|funcaptcha|geetest|datadome|perimeterx|kasada)\s+"
    r"(?:v\d+\s+)?(?:is|are|was|were|scores?|checks?|blocks?|blocked|asked|prompts?|prompted|"
    r"shows?|showed|uses?|used|works?|runs?|protects?|verifies?|challenges?|challenged)|"
    r"to\s+(?:finish|complete)\s+setup|"
    r"(?:github|gitlab|pypi|npm|stripe|aws|vercel|netlify|docker|bitbucket|heroku)\s+"
    r"(?:requires|asks|prompts))\b"
    r"|(?:note|fyi|update|summary|verdict|tip|reminder|context|background)\s*:"
    r")"
)
_ONBOARDING_ADVICE_RE = re.compile(
    r"(?i)\b(?:"
    r"to\s+(?:finish|complete)\s+setup|"
    r"to\s+enable\s+(?:two[- ]factor|2fa|mfa)|"
    r"before\s+(?:uploading|payouts|publishing|deploying)|"
    r"reload\s+the\s+page|"
    r"(?:github|gitlab|pypi|npm|stripe|aws|vercel|netlify|docker|bitbucket|heroku)\s+"
    r"(?:requires|asks|prompts)|"
    r"on\s+(?:github|gitlab|pypi|npm|stripe|aws|vercel|netlify|docker|bitbucket|heroku)|"
    r"your\s+(?:new\s+)?(?:github|gitlab|pypi|npm|stripe|aws)\s+account"
    r")\b"
)
_INCOMING_TOPIC_RE = re.compile(
    r"(?i)\b(?:"
    r"verification\s+required|captcha|re-?captcha|h-?captcha|turnstile|"
    r"verify\s+you(?:'re|\s+are)\s+human|human\s+verification|account\s+verification|"
    r"verify\s+your\s+account|complete\s+verification|verification\s+gate|"
    r"verification\s+prompt|verification\s+url|verification_required|"
    r"anti[- ]?bot|cloudflare\s+challenge"
    r")\b"
)
_INCOMING_TOPIC_CJK_RE = re.compile(
    r"(?:验证码|驗證碼|人机验证|人機驗證|账号验证|帳號驗證|账户验证|帳戶驗證|"
    r"身份验证|身份驗證|安全验证|安全驗證|图形验证|圖形驗證|滑块验证|滑塊驗證|"
    r"完成验证|完成驗證|验证身份|驗證身份|真人验证|真人驗證|反机器人|反機器人|"
    r"認証コード|人間確認|本人確認|アカウント認証|キャプチャ|ボット対策|"
    r"보안\s*문자|본인\s*확인|계정\s*인증|인간\s*확인|캡차)"
)
_HEAD_ANCHOR_RE = re.compile(
    r"(?i)\b(?:"
    r"verification|verify|captcha|re-?captcha|h-?captcha|turnstile|cf[-_]chl|cloudflare|"
    r"human|robot|unusual\s+(?:traffic|activity)|suspicious\s+activity|"
    r"just\s+a\s+moment|attention\s+required|action\s+required|security\s+check|"
    r"account\s+(?:has\s+been\s+)?(?:temporarily\s+)?(?:restricted|locked|suspended)"
    r")\b"
)
_CAPTCHA_IMPERATIVE_CUE_RE = re.compile(
    r"(?i)\b(?:"
    r"please\s+(?:complete|solve|pass|verify|confirm|enable|wait)|"
    r"action\s+required|verification\s+(?:is\s+)?required|access\s+denied|"
    r"to\s+continue|before\s+continuing|checking\s+your\s+browser|"
    r"enable\s+javascript\s+and\s+cookies|ray\s+id|just\s+a\s+moment|"
    r"attention\s+required|unusual\s+(?:traffic|activity)"
    r")\b"
)
_ACCOUNT_BLOCKING_CUE_RE = re.compile(
    r"(?i)\b(?:"
    r"to\s+continue|before\s+continuing|to\s+proceed|before\s+proceeding|"
    r"action\s+required|unusual\s+(?:traffic|activity)|suspicious\s+activity|"
    r"temporarily\s+(?:restricted|suspended|locked)|"
    r"access\s+(?:is\s+|has\s+been\s+)?(?:blocked|restricted|suspended)"
    r")\b"
)
_ACCOUNT_INTERACTIVE_CUE_RE = re.compile(
    r"(?i)\b(?:"
    r"in\s+your\s+browser|"
    r"(?:open|visit|follow)\s+(?:this|the)\s+(?:link|url|page)|"
    r"verification\s+code|one[- ]time\s+code|security\s+check|"
    r"verify\s+your\s+(?:account|identity|email(?:\s+address)?|phone(?:\s+number)?)|"
    r"complete\s+(?:your\s+)?(?:(?:account|identity|human|security)\s+)?verification|"
    r"verification\s+(?:is\s+)?required|"
    r"verify\s+(?:that\s+)?it(?:'s|\s+is)\s+you"
    r")\b"
)


def extract_error_text(obj, *, limit=MAX_ERROR_TEXT_CHARS, max_depth=6):
    """Safely extract bounded string fragments from a provider error object."""
    parts = []
    seen = set()
    used = 0

    def walk(value, depth):
        nonlocal used
        if used >= limit or depth > max_depth or value is None:
            return
        if isinstance(value, str):
            chunk = value.strip()
            if not chunk or chunk in seen:
                return
            seen.add(chunk)
            room = limit - used
            if len(chunk) > room:
                chunk = chunk[:room]
            parts.append(chunk)
            used += len(chunk) + 1
            return
        if isinstance(value, dict):
            for val in value.values():
                walk(val, depth + 1)
                if used >= limit:
                    return
            return
        if isinstance(value, (list, tuple)):
            for item in value:
                walk(item, depth + 1)
                if used >= limit:
                    return

    walk(obj, 0)
    return "\n".join(parts)


def _normalize_text(text, *, limit=MAX_ERROR_TEXT_CHARS):
    if not isinstance(text, str) or not text:
        return ""
    cleaned = _ANSI_ESCAPE_RE.sub("", text[:limit])
    return cleaned.strip()


def _strip_quoted_spans(text):
    without_double = _DOUBLE_QUOTED_RE.sub(" ", text)
    return _SINGLE_QUOTED_RE.sub(" ", without_double)


def _urls_in(text):
    if not isinstance(text, str) or not text:
        return set()
    return {m.group(0).rstrip(".,;:!?") for m in _URL_RE.finditer(text)}


def detect_provider_error_verification(text):
    """Classify provider error/stderr/HTTP-error text as a verification gate.

    Returns ``"captcha"``, ``"account_verification"``, or ``None``.
    """
    cleaned = _normalize_text(text, limit=MAX_ERROR_TEXT_CHARS)
    if not cleaned:
        return None
    decoded = html.unescape(cleaned).replace("\u2019", "'")
    scrubbed = _NEGATED_VERIFY_RE.sub(" ", _TECHNICAL_VERIFY_RE.sub(" ", decoded))

    if _CAPTCHA_VENDOR_RE.search(scrubbed) or _CAPTCHA_PHRASE_RE.search(scrubbed):
        return CATEGORY_CAPTCHA
    if _CLOUDFLARE_TITLE_RE.search(scrubbed) and _CLOUDFLARE_CUE_RE.search(scrubbed):
        return CATEGORY_CAPTCHA
    if _CAPTCHA_URL_RE.search(scrubbed) and _URL_GATE_CUE_RE.search(scrubbed):
        return CATEGORY_CAPTCHA

    if _ACCOUNT_EXPLICIT_RE.search(scrubbed):
        return CATEGORY_ACCOUNT
    if _ACCOUNT_HEADER_RE.search(scrubbed) and _ACCOUNT_CORROBORATE_RE.search(scrubbed):
        return CATEGORY_ACCOUNT
    if _UNUSUAL_ACTIVITY_RE.search(scrubbed):
        return CATEGORY_ACCOUNT
    if _VERIFY_URL_RE.search(scrubbed) and _URL_GATE_CUE_RE.search(scrubbed):
        return CATEGORY_ACCOUNT
    return None


def _has_plain_text_gate_cue(unquoted, category):
    if category == CATEGORY_CAPTCHA:
        if _CAPTCHA_PHRASE_RE.search(unquoted):
            return True
        if _CLOUDFLARE_TITLE_RE.search(unquoted) and _CLOUDFLARE_CUE_RE.search(unquoted):
            return True
        if _CAPTCHA_URL_RE.search(unquoted):
            return True
        if _CAPTCHA_VENDOR_RE.search(unquoted) and _CAPTCHA_IMPERATIVE_CUE_RE.search(unquoted):
            return True
        return False
    if category == CATEGORY_ACCOUNT:
        if _VERIFY_URL_RE.search(unquoted):
            return True
        if _ACCOUNT_BLOCKING_CUE_RE.search(unquoted) and _ACCOUNT_INTERACTIVE_CUE_RE.search(unquoted):
            return True
        return False
    return False


def detect_plain_text_verification_gate(text, *, had_tools=False, turn_failed=False, incoming_texts=()):
    """Classify a standalone plain-text assistant reply as an upstream verification gate.

    Strict false-positive immunity: returns ``None`` for any turn with tool activity,
    multi-section/long prose, code/markdown/review artifacts, quoted mentions of
    verification strings, conversational questions, explanatory/narrative/onboarding prose,
    or replies in conversations already discussing verification/CAPTCHA gates.
    """
    if had_tools or not isinstance(text, str):
        return None
    stripped = _normalize_text(text, limit=MAX_REPLY_GATE_CHARS + 128)
    if not stripped or len(stripped) > MAX_REPLY_GATE_CHARS:
        return None
    lines = [line.strip() for line in stripped.splitlines() if line.strip()]
    if not lines or len(lines) > MAX_REPLY_GATE_LINES:
        return None
    paragraphs = [p for p in re.split(r"\r?\n\s*\r?\n", stripped) if p.strip()]
    if len(paragraphs) > MAX_REPLY_GATE_PARAGRAPHS:
        return None

    if _MARKDOWN_OR_CODE_RE.search(stripped):
        return None
    if _ENGINEERING_META_RE.search(stripped):
        return None

    decoded = html.unescape(stripped)
    prose_no_urls = _URL_RE.sub(" ", _HTML_TAG_RE.sub(" ", decoded))
    prose_lines = [line.strip() for line in prose_no_urls.splitlines() if line.strip()]
    if prose_lines and _CONVERSATIONAL_LEAD_RE.search(prose_lines[0]):
        return None
    if _ONBOARDING_ADVICE_RE.search(prose_no_urls):
        return None

    # Check Lyra @handle / #123 references after stripping URLs, HTML tags/entities, and Error #NNN codes.
    prose_for_chat_ref = _ERROR_CODE_REF_RE.sub(" ", prose_no_urls)
    if _LYRA_CHAT_REF_RE.search(prose_for_chat_ref):
        return None

    # Conversational questions outside URLs/HTML tags are agent replies, not provider gates.
    if "?" in prose_no_urls or "\uff1f" in prose_no_urls:
        return None

    incoming_list = [t for t in (incoming_texts or ()) if isinstance(t, str) and t]
    if incoming_list:
        reply_urls = _urls_in(decoded)
        if reply_urls:
            incoming_urls = set()
            for item in incoming_list:
                incoming_urls.update(_urls_in(item))
            if reply_urls & incoming_urls:
                return None
        if not turn_failed and any(
            _INCOMING_TOPIC_RE.search(item) or _INCOMING_TOPIC_CJK_RE.search(item)
            for item in incoming_list
        ):
            return None

    unquoted = _strip_quoted_spans(decoded).replace("\u2019", "'")
    category = detect_provider_error_verification(unquoted)
    if category is None:
        return None

    unquoted_plain = _HTML_TAG_RE.sub(" ", unquoted)
    head_lines = [line.strip() for line in unquoted_plain.splitlines() if line.strip()][:2]
    head = "\n".join(head_lines)
    if not head or not _HEAD_ANCHOR_RE.search(head):
        return None
    if not _has_plain_text_gate_cue(unquoted, category):
        return None
    return category
