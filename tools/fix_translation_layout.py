# -*- coding: utf-8 -*-
"""译书成品排版修复（不改译文内容，只修结构与标记）。

处理项：
  1. 段末 / 段中残留的破译占位符 ~ 及其造成的重复标点
  2. 整段未破译的密文段 -> 占位提示（若尾巴上还有中文则救回来）
  3. 脚注 p.fn 混在正文中间 -> 正文断段合并 + 脚注统一移到章末
  4. ASCII 单引号对白 -> 中文引号（跨段状态机，跳过英文段/密文段）
  5. Zombieslayer：被合并的相邻对白段在 右引号/左引号 交界处拆开
  6. Zombieslayer：文件开头重复两遍的书名残留

用法：
    python fix_translation_layout.py [目录或 epub ...] [--dry]
"""
import re
import sys
import os
import glob
import zipfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

LQ, RQ = "“", "”"
APOS = "'"

CJK = re.compile(r"[\u4e00-\u9fff]")
LAT = re.compile(r"[A-Za-z]")
P_RE = re.compile(r"<p\b([^>]*)>(.*?)</p>", re.S)
BODY_RE = re.compile(r"(<body[^>]*>)(.*?)(</body>)", re.S)
# 段末的句末标点；不是这些说明正文被脚注拦腰截断
SENT_END = "。！？…”』」）).!?"
CIPHER_PREFIX = re.compile(
    r"^[~^A-Za-z0-9'\"(){}\[\]<>|:;,.!?/\\\-_*+=]{6,}[ '\"]*(?=[\u4e00-\u9fff])"
)

GAP_NOTE = "［此处原文未能破译，内容缺失］"

EXTRA_CSS = """
p.gap { text-indent: 0; text-align: center; color: #888; font-size: .9em;
        margin: 1em 0; letter-spacing: .1em; }
hr.fnsep { border: 0; border-top: 1px solid #bbb; margin: 2em 15% 1em; }
div.fnbox { font-size: .88em; color: #333; }
div.fnbox h2 { font-size: 1em; letter-spacing: .1em; text-align: center;
               margin: 0 0 .8em; font-weight: normal; }
div.fnbox p { text-indent: 0; margin: 0 0 .5em; padding-left: 1.6em;
              text-align: justify; }
div.fnbox span.fnno { display: inline-block; width: 1.6em; margin-left: -1.6em;
                      text-align: right; padding-right: .3em; color: #666; }
"""


class Stats(dict):
    def __init__(self):
        super().__init__()
        self["pages"] = 0
        self.log = []

    def bump(self, k, n=1):
        self[k] = self.get(k, 0) + n


def strip_tags(s):
    return re.sub(r"<[^>]+>", "", s)


def is_cipher(s):
    """整段未破译：~ 密度高"""
    s = s.strip()
    if len(s) <= 12:
        return False
    t = s.count("~")
    return t >= 5 and t / len(s) > 0.15


def salvage_from_cipher(s):
    """密文段尾巴上若还有中文（密文前缀 + 已破译内容），把中文救出来"""
    if "~" not in s:
        return None
    m = CIPHER_PREFIX.match(s)
    if not m:
        return None
    rest = s[m.end():].strip()
    if len(CJK.findall(rest)) < 4:
        return None
    if rest.count("~") >= 5 and rest.count("~") / max(len(rest), 1) > 0.15:
        return None
    return rest


def is_english(s):
    s = strip_tags(s).strip()
    return len(LAT.findall(s)) > 25 and len(CJK.findall(s)) == 0


# 段首的破译残渣：全大写/符号（不含小写字母），后跟中文。如 "RW7“（我们…"、"JURGEN'W BEWWISWIWSW 尽管…"
JUNK_HEAD = re.compile(
    r"^[A-Z0-9~^'\"(){}\[\]<>|:;,.!?/\\\-_*+=][A-Z0-9~^'\"(){}\[\]<>|:;,.!?/\\\-_*+= ]{3,}"
    r"(?=[一-鿿])"
)


def trim_junk_head(s):
    """砍掉段首那截破译残渣，保留后面的中文（保守：全字母/空格的缩写不动）"""
    m = JUNK_HEAD.match(s)
    if not m:
        return s
    head = m.group(0)
    if not re.search(r"[^A-Z ]", head):        # 纯大写缩写，可能是正常术语
        return s
    return s[m.end():].lstrip()


def is_blank(t):
    """只剩空白或 &nbsp; 的段落"""
    return re.sub(r"&nbsp;|&#160;|\s", "", t) == ""


def clean_tilde(s):
    """删除破译占位符 ~，并清掉因此产生的重复标点"""
    if "~" not in s:
        return s
    s = s.replace("~", "")
    s = re.sub(r"([。，、；：！？])(?:\s*\1)+", r"\1", s)
    return s.strip()


LONE_LATIN = re.compile(r"([。！？，、；：])\s*[A-Z]{1,2}[0-9]?\s*$")
LONE_LATIN_MID = re.compile(r"([。！？，、；：])\s*[A-Z]{1,2}\s*(?=[一-鿿])")


def strip_lone_latin(s):
    """清掉破译残渣：中文标点旁边孤立的大写字母或编号（"。K"、"。 X 我"、"恼火。L6"）"""
    s = LONE_LATIN.sub(r"\1", s)
    s = LONE_LATIN_MID.sub(r"\1", s)
    return s


def clean_fn_text(s):
    """脚注正文：清掉破译残渣留下的 [ ] 围栏"""
    s = clean_tilde(s)
    s = re.sub(r"^[\s\[\]]{1,6}", "", s)
    s = re.sub(r"[\s\[\]]{2,}$", "", s)
    return s.strip()


NARR_VERB = re.compile(
    "(?:说道|问道|答道|应道|喊道|叫道|吼道|笑道|叹道|"
    "说|问|答|喊|叫|吼|告诉|咕哝|嘟囔|低语|耳语)"
)
NARR_SUBJ = re.compile(r"^([^“”']{0,5}?)")
# 连词/否定/疑问开头说明这是「对白内容」而不是「某人说」
NARR_BAD = set("再也就又还但而因如虽不没谁哪听问")


def is_narration(rest):
    """rest = 引号之后的文本。判断它是不是「某人说…」这种引述标记。

    光看动词不够——"我同意，"我说 里的「同意」、"'再说，这也能…'" 里的
    「说」都会误命中，所以还要求动词前的短主语是干净的人称/人名。
    """
    m = NARR_SUBJ.match(rest)
    if not m:
        return False
    subj = m.group(1)
    if not NARR_VERB.match(rest[m.end():]):
        return False
    if any(ch in NARR_BAD for ch in subj):
        return False
    if re.search(r"[，。！？；：、]", subj):    # 主语里带标点 = 前面是完整句子
        return False
    return True


def convert_quotes(s, in_quote=False):
    """ASCII 单引号 -> 中文引号。

    对白可能跨段（英文排版段末不加收尾引号），开/闭由跨段状态决定而不是
    简单交替。两条硬规则：
      - 词内撇号（T'924）两侧是字母数字，原样保留
      - 单引号后面紧跟叙述动词（他说/我问道/菲利克斯喊道）= 收尾引号
    返回 (新文本, 段落结束时的引号状态)。
    """
    out = []
    for i, ch in enumerate(s):
        if ch == APOS:
            prev = s[i - 1] if i > 0 else ""
            nxt = s[i + 1] if i + 1 < len(s) else ""
            if prev.isalnum() and nxt.isalnum():
                out.append(ch)              # 撇号，原样
            elif is_narration(s[i + 1:i + 14]):
                out.append(RQ)              # 后跟叙述 -> 收尾
                in_quote = False
            elif in_quote:
                out.append(RQ)
                in_quote = False
            else:
                out.append(LQ)
                in_quote = True
        elif ch == LQ:
            in_quote = True
            out.append(ch)
        elif ch == RQ:
            in_quote = False
            out.append(ch)
        else:
            out.append(ch)
    s = "".join(out)
    s = re.sub("([“”])[ \t]+", r"\1", s)     # 引号后不留空格
    return s, in_quote


def process_page(html, stats, opts, qstate):
    m = BODY_RE.search(html)
    if not m:
        return html
    body = m.group(2)

    paras = []
    pos = 0
    for pm in P_RE.finditer(body):
        paras.append(body[pos:pm.start()])
        paras.append((pm.group(1), pm.group(2)))
        pos = pm.end()
    tail_raw = body[pos:]

    cleaned = []
    for item in paras:
        if isinstance(item, str):
            cleaned.append(("raw", None, item))
            continue
        attrs, raw = item
        txt = strip_tags(raw).strip()
        is_fn = 'class="fn"' in attrs or "class='fn'" in attrs

        if is_fn:
            cleaned.append(("fn", attrs, txt))
        elif is_blank(txt):
            cleaned.append(("empty", attrs, ""))
        elif is_cipher(txt):
            salv = salvage_from_cipher(txt)
            if salv:
                stats.bump("密文段-救回中文")
                cleaned.append(("text", attrs, salv))
            else:
                stats.bump("密文段-占位")
                cleaned.append(("gap", attrs, GAP_NOTE))
        elif is_english(txt):
            stats.bump("英文未翻译段(保留)")
            cleaned.append(("text", attrs, raw))
        else:
            new = txt
            if CIPHER_PREFIX.match(new) and "~" in new:
                new = CIPHER_PREFIX.sub("", new).strip()
                stats.bump("去密文前缀")
            trimmed = trim_junk_head(new)
            if trimmed != new:
                stats.bump("去行首乱码")
                new = trimmed
            before = new
            new = clean_tilde(new)
            if new != before:
                stats.bump("清~残留")
            after_latin = strip_lone_latin(new)
            if after_latin != new:
                stats.bump("清孤立残渣字母")
                new = after_latin
            if is_blank(new):          # 整段只有一个 ~ 之类，清完就空了
                cleaned.append(("empty", attrs, ""))
                continue
            if CJK.search(new):
                # 没有单引号的段落也要过一遍：段落里的中文引号会改变跨段状态
                was = new.count(APOS)
                new, qstate[0] = convert_quotes(new, qstate[0])
                if was:
                    stats.bump("引号转中文")
                    if was % 2:
                        stats.log.append("  [奇数引号] " + new[:90])
            cleaned.append(("text", attrs, new))

    # ---- 去掉文件开头重复的书名残留（<p> 之间夹着空白节点，要跳过）----
    if opts.get("drop_lead_title"):
        k = 0
        while k < len(cleaned) and cleaned[k][0] in ("raw", "empty"):
            k += 1
        if k < len(cleaned) and cleaned[k][0] == "text":
            t0 = cleaned[k][2].strip()
            m2 = k + 1
            while m2 < len(cleaned) and cleaned[m2][0] in ("raw", "empty"):
                m2 += 1
            dup = (t0 and len(t0) <= 15
                   and not re.search(r"[。！？，、]", t0)
                   and m2 < len(cleaned) and cleaned[m2][0] == "text"
                   and cleaned[m2][2].strip() == t0)
            if dup:
                j = k
                while j < len(cleaned):
                    if cleaned[j][0] == "text" and cleaned[j][2].strip() == t0:
                        cleaned[j] = ("empty", cleaned[j][1], "")   # 置空，渲染时丢弃
                        stats.bump("删开头重复书名")
                        j += 1
                    elif cleaned[j][0] in ("raw", "empty"):
                        j += 1
                    else:
                        break

    # ---- 拆开被合并的相邻对白 ----
    if opts.get("split_dialogue"):
        split_out = []
        for kind, attrs, txt in cleaned:
            if kind == "text" and (RQ + LQ) in txt:
                chunks = [c for c in re.split("(?<=%s)(?=%s)" % (RQ, LQ), txt) if c.strip()]
                if len(chunks) > 1:
                    stats.bump("拆开合并对白", len(chunks) - 1)
                for c in chunks:
                    split_out.append(("text", attrs, c))
            else:
                split_out.append((kind, attrs, txt))
        cleaned = split_out

    # ---- 脚注归位：正文断段合并 + 脚注移到章末 ----
    out_paras = []
    fns = []
    i = 0
    while i < len(cleaned):
        kind, attrs, txt = cleaned[i]
        if kind == "fn":
            fns.append(txt)
            # 找到正文里最近的 text 段（跳过 <p> 之间的空白节点）
            k = len(out_paras) - 1
            while k >= 0 and out_paras[k][0] != "text":
                k -= 1
            if k >= 0:
                prev = out_paras[k][2].rstrip()
                if prev and prev[-1] not in SENT_END:
                    j = i + 1
                    while j < len(cleaned) and cleaned[j][0] in ("empty", "raw"):
                        j += 1
                    if j < len(cleaned) and cleaned[j][0] == "text":
                        out_paras[k] = ("text", out_paras[k][1],
                                        prev + cleaned[j][2].lstrip())
                        stats.bump("脚注截断-合并回一段")
                        i = j + 1
                        continue
            i += 1
            continue
        out_paras.append((kind, attrs, txt))
        i += 1

    if fns:
        stats.bump("脚注移至章末", len(fns))

    def render(kind, attrs, txt):
        if kind == "raw":
            return txt
        if kind == "empty":
            return ""
        if kind == "gap":
            a = attrs or ""
            a = a.replace('class="', 'class="gap ', 1) if 'class="' in a else ' class="gap"'
            return "<p%s>%s</p>" % (a, GAP_NOTE)
        return "<p%s>%s</p>" % (attrs, txt)

    body_new = "".join(render(k, a, t) for k, a, t in out_paras) + tail_raw
    if fns:
        box = ['<hr class="fnsep"/>', '<div class="fnbox">', "<h2>注释</h2>"]
        for n, t in enumerate(fns, 1):
            box.append('<p><span class="fnno">%d.</span>%s</p>' % (n, clean_fn_text(t)))
        box.append("</div>")
        body_new += "".join(box)

    return html[: m.start(2)] + "\n" + body_new + "\n" + html[m.end(2):]


def fix_epub(path, opts, dry=False):
    stats = Stats()
    zin = zipfile.ZipFile(path)
    names = zin.namelist()
    qstate = [False]           # 引号开/闭状态，跨文件（按 spine 顺序）延续
    out = {}
    for n in names:
        data = zin.read(n)
        if n.endswith((".xhtml", ".html")):
            out[n] = process_page(data.decode("utf-8"), stats, opts, qstate).encode("utf-8")
            stats["pages"] += 1
        elif n.endswith(".css"):
            css = data.decode("utf-8")
            out[n] = (css.rstrip() + "\n" + EXTRA_CSS).encode("utf-8") \
                if "fnbox" not in css else data
        else:
            out[n] = data
    zin.close()

    if dry:
        return stats

    tmp = path + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zo:
        if "mimetype" in names:
            zi = zipfile.ZipInfo("mimetype")
            zi.compress_type = zipfile.ZIP_STORED
            zo.writestr(zi, b"application/epub+zip")
        for n in names:
            if n == "mimetype":          # 已经在最前面单独写过（不压缩）
                continue
            zo.writestr(n, out[n])
    os.replace(tmp, path)
    return stats


BOOKS = {
    "Cain": dict(split_dialogue=False, drop_lead_title=False),
    "Death": dict(split_dialogue=False, drop_lead_title=False),
    "Zombie": dict(split_dialogue=True, drop_lead_title=True),
}

if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry = "--dry" in sys.argv
    targets = args or [
        r"<WORKSPACE>/agentworkplace2/epub-translator/projects/cb1605a0/output",
        r"<WORKSPACE>/agentworkplace2/epub-translator/projects/191bb1bb/output",
        r"<WORKSPACE>/agentworkplace2/epub-translator/projects/54a03d9a/output",
    ]
    for t in targets:
        files = sorted(glob.glob(os.path.join(t, "*.epub"))) if os.path.isdir(t) else [t]
        for f in files:
            base = os.path.basename(f)
            opts = BOOKS["Zombie"] if "Zombie" in base else \
                BOOKS["Death"] if "Death" in base else BOOKS["Cain"]
            st = fix_epub(f, opts, dry=dry)
            print("=" * 64)
            print(("DRY  " if dry else "FIX  ") + base)
            for k in sorted(st):
                if k != "pages":
                    print("   %-22s %s" % (k, st[k]))
            for line in st.log[:12]:
                print(line)
