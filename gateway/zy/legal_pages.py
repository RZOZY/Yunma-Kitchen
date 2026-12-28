"""Public community terms and privacy notices. No login or remote assets required."""

from .csp import CSP_NONCE_PLACEHOLDER
from .ui_theme import FAVICON_LINK_HTML, THEME_BOOT_SCRIPT, THEME_SHARED_CSS


def _page(title: str, english: str, body: str) -> str:
    nonce = f'nonce="{CSP_NONCE_PLACEHOLDER}"'
    boot = THEME_BOOT_SCRIPT.strip()
    if not boot.startswith("<script"):
        boot = f"<script {nonce}>{boot}</script>"
    elif boot.startswith("<script>"):
        boot = boot.replace("<script>", f"<script {nonce}>", 1)
    css = THEME_SHARED_CSS.strip()
    if not css.startswith("<style"):
        css = f"<style {nonce}>{css}</style>"
    elif css.startswith("<style>"):
        css = css.replace("<style>", f"<style {nonce}>", 1)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>雲猫小锅饭 · {title} / {english}</title>
{FAVICON_LINK_HTML}
{boot}
{css}
<style {nonce}>
body.legal {{ display:block; margin:0; min-height:100vh; height:auto; overflow:auto;
  background:var(--bg, #eef7f4); color:var(--text, #102422);
  font: 0.96rem/1.85 system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif; overflow-wrap:anywhere }}
.legal main {{ width:min(45rem, 90%); margin:clamp(1.2rem,4vw,2.6rem) auto;
  background:var(--surface, #ffffff); border:1px solid var(--outline-variant, var(--border));
  border-radius:var(--radius-card, 18px); box-shadow:var(--shadow-card);
  padding:clamp(1.4rem,4.5vw,2.6rem) }}
.legal nav,.legal footer {{ display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:1rem }}
.legal a {{ color:var(--primary-ink, #0b6d62); text-decoration:none; font-weight:600 }}
.legal a:hover {{ text-decoration:underline; text-underline-offset:.25em }}
.legal header {{ margin:1.6rem 0 1.4rem; padding-bottom:1rem; border-bottom:1px solid var(--border) }}
.legal h1 {{ font-size:clamp(1.45rem,4vw,2rem); line-height:1.35; margin:.2em 0 }}
.legal header span {{ font-size:.88rem; letter-spacing:.04em; color:var(--muted) }}
.legal h2 {{ margin:1.5em 0 .35em; font-size:1.08rem; color:var(--text) }}
.legal p,.legal li {{ margin:.45em 0; color:var(--text) }}
.legal ul {{ padding-left:1.4em }}
.legal code {{ font-size:.88em; padding:2px 6px; border-radius:6px; background:var(--surface-low); border:1px solid var(--border) }}
.legal footer {{ margin-top:2.2rem; border-top:1px solid var(--border);
  padding-top:1rem; font-size:.88rem; color:var(--muted) }}
</style>
</head>
<body class="legal"><main>
<nav aria-label="站点导航"><strong>雲猫小锅饭</strong><a href="/portal">返回社区门户</a></nav>
<header><h1>{title}</h1><span lang="en">{english}</span></header>
{body}
<footer><a href="/terms">服务条款</a><a href="/privacy">隐私政策</a><a href="/portal">社区门户</a></footer>
</main></body></html>"""


TERMS_HTML = _page("非商业社区公益服务条款", "Terms of Service", """
<p>雲猫小锅饭是由社区志愿者维护的非商业、非营利 AI 反向代理网关。服务仅向通过指定 Discord 社区成员身份及身份组验证的成员开放，供个人学习、创作与交流使用。</p>
<h2>请妥善保管个人访问权限</h2>
<p>请使用自己的账号和密钥。发现密钥泄露时，请立即在社区门户轮换密钥。离开社区或不再具备所需身份组后，访问权限可能失效。</p>
<h2>禁止的行为</h2>
<ul>
<li>商业转售、收费代用，或将公益额度用于商业服务。</li>
<li>买卖、出借或共享账号、密钥及访问权限。</li>
<li>自动化爬取、机器人抢额、批量注册、刷请求或绕过限流。</li>
<li>以虚假请求消耗额度、恶意占用资源或干扰其他成员使用。</li>
</ul>
<h2>四个窗口如何分配额度</h2>
<p>每日配额按北京时间 16:00 重置，美国太平洋夏令时期间为北京时间 15:00。下次重置时间、常规四个申请窗口和可申请份额以门户为准。窗口结束后，系统按模型池的可用额度加权抽签。申请量、当日连续未中签次数和信用记录都会影响权重，提交申请不保证中签。</p>
<p>请按需申请，并尽早归还不用的份额。结算时，符合条件的归还量会从有效份额中扣除。无豁免时，完全未使用记两层信用处罚，使用过但浪费率超过 40% 记一层。符合履约条件可减一层。累计达到三层将暂停申请，可在门户提交申诉。</p>
<h2>服务范围与变更</h2>
<p>志愿者按现状（AS IS）提供服务。上游变化、维护或资源不足都可能影响模型、额度和可用时间。请自行核实 AI 输出，保留重要资料。对违反上述规则的账号，社区可限制访问或撤销资格。</p>
<p>有关个人信息的处理方式，请阅读<a href="/privacy">隐私政策</a>。如有疑问，请通过所在 Discord 社区联系管理员。</p>
""")


PRIVACY_HTML = _page("隐私政策与数据最小化说明", "Privacy Policy", """
<p>雲猫小锅饭以数据最小化为原则。我们使用必要的身份和调用记录来验证社区资格、分配公益额度、处理申诉并防止滥用。</p>
<h2>Discord 身份验证</h2>
<p>Discord OAuth2 仅申请 <code>identify</code> 和 <code>guilds.members.read</code>，用于确认你的身份、指定服务器成员资格及所需身份组，并在后续复核资格。我们不读取或保存 Discord 私信。</p>
<p>门户保存 Discord 用户 ID、显示身份、身份组及验证状态。用于复核资格的 OAuth 访问令牌和刷新令牌在落盘前使用带认证的加密方式（AEAD）保护。</p>
<h2>对话内容与调用日志</h2>
<p>网关需要将你的提示词转发给所选模型的上游服务，并将回复传回客户端。上游服务按其自身政策处理请求，请勿提交密码、密钥或其他敏感资料。</p>
<p>调用日志默认关闭正文保存（<code>save_payload=0</code>），默认不记录提示词或模型回复。只有全局和对应密钥的正文记录设置同时开启时，日志才会保存部分请求与回复。请求处理、反滥用检查和缓存功能可能处理对话内容。</p>
<h2>运行与安全记录</h2>
<p>为核算配额和排查异常，调用日志记录时间、用户和密钥标识、协议、模型 ID、令牌数量、HTTP 状态、耗时、缓存情况和错误摘要。安全检查还可记录客户端 IP、User-Agent 及异常标记。调用日志表按全站最近 50,000 条滚动保留。</p>
<p>抽签与信用记录包括申请、发放、使用、归还及申诉情况。登录后，你可以在门户查看自己的调用和抽签记录。个人记录接口不返回上游账号、客户端 IP、User-Agent 或请求与回复正文。</p>
<h2>你可以做什么</h2>
<p>你可以随时退出门户或轮换个人密钥，也可以在 Discord 的已授权应用中撤销授权。退出登录会清除浏览器中的门户会话，不会删除既有配额记录。如需更正资料或咨询数据处理，请通过所在 Discord 社区联系管理员。</p>
""")
