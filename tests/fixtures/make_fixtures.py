"""Generates the synthetic HTML fixtures used by the tests (original text, no real sites).

Run: ``uv run python tests/fixtures/make_fixtures.py``. The generated .html files are committed.
"""

from __future__ import annotations

from pathlib import Path

HERE = Path(__file__).parent

CHROME_TOP = """
<header class="site-header"><nav><ul>
<li><a href="/">Home</a></li><li><a href="/recipes/">Recipes</a></li><li><a href="/gear/">Gear</a></li>
<li><a href="/about/">About</a></li><li><a href="/contact/">Contact</a></li></ul></nav></header>
<div id="cookie-banner" class="cookie-consent">We use cookies to improve your experience.
<button>Accept all cookies</button><button>Manage preferences</button></div>
<div class="ad ad-top">ADVERTISEMENT: Buy the SuperGrinder 3000 today, 50% off!</div>
"""
CHROME_BOTTOM = """
<aside class="sidebar"><h3>Popular posts</h3><ul>
<li><a href="/p/1">Ten mugs we love</a></li><li><a href="/p/2">Our favourite kettles</a></li>
<li><a href="/p/3">Subscribe to the newsletter</a></li></ul></aside>
<section id="comments" class="comments"><h3>3 Comments</h3>
<div class="comment">Great post, thanks! I tried it and loved it. - Sam</div>
<div class="comment">Mine came out bitter, any idea why? - Alex</div></section>
<footer class="site-footer"><p>© 2026 Example Coffee Blog. All rights reserved.</p>
<a href="/privacy">Privacy policy</a> <a href="/terms">Terms</a></footer>
"""


def page(
    title: str,
    body: str,
    *,
    lang: str = "en",
    canonical: str | None = None,
    jsonld: str = "",
    head_extra: str = "",
    chrome: bool = True,
) -> str:
    canon = f'<link rel="canonical" href="{canonical}">' if canonical else ""
    ld = f'<script type="application/ld+json">{jsonld}</script>' if jsonld else ""
    top, bottom = (CHROME_TOP, CHROME_BOTTOM) if chrome else ("", "")
    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><title>{title} | Example Blog</title>
<meta property="og:site_name" content="Example Coffee Blog">
<meta property="og:image" content="https://example-coffee.test/img/hero.jpg">
{canon}{ld}{head_extra}</head>
<body>{top}<main><article>{body}</article></main>{bottom}</body></html>
"""


EN_PARAS = [
    "Cold brew coffee is made by steeping coarsely ground beans in cold or room-temperature water for many hours. Because no heat is involved, the extraction is slow and gentle, and the resulting drink tastes smoother and less acidic than coffee brewed with hot water.",
    "The method is forgiving, which makes it a good place to start if you have never brewed coffee at home. You need only a jar, a filter and some patience. In this guide we walk through the ratio, the grind size, the steeping time and the most common mistakes.",
    "Start with a ratio of one part coffee to eight parts water by weight. This produces a concentrate that you dilute later with water or milk. If you prefer a ready-to-drink cold brew, use a ratio closer to one to fifteen and skip the dilution step entirely.",
    "Grind size matters more than most people expect. A coarse grind, similar to rough sea salt, keeps the brew from turning muddy and makes filtering much easier. Fine grounds over-extract during a long steep and push bitter, woody flavours into the cup.",
    "Steep the coffee for twelve to eighteen hours. Shorter steeps taste thin and grassy, while steeps longer than a day often taste flat. Keep the jar in the fridge if your kitchen is warm, and stir the grounds once after the first hour so that everything is wet.",
    "When the time is up, strain the concentrate through a paper filter or a fine cloth. Do not squeeze the grounds, because pressing them releases fine particles and bitterness. The finished concentrate keeps well in a sealed bottle in the fridge for about a week.",
    "Most problems with cold brew come from three sources: grounds that are too fine, a steep that is too long, or beans that are stale. If your coffee tastes bitter, coarsen the grind first. If it tastes weak, lengthen the steep or use more coffee before changing anything else.",
    "Finally, choose beans you already enjoy as hot coffee. Medium and dark roasts give chocolate and caramel notes that many people associate with cold brew, while light roasts give a brighter, fruitier glass. Experiment with one variable at a time and write down what you changed.",
]
EN_BODY = (
    "<h1>How to Make Cold Brew Coffee at Home: A Complete Guide</h1>"
    '<p class="byline">By Jane Doe · Published March 3, 2026 · Updated October 10, 2026</p>'
    f'<p>{EN_PARAS[0]}</p><p>{EN_PARAS[1]} See also the <a href="https://coffee-science.test/extraction">extraction primer</a>.</p>'
    f"<h2>Choosing the ratio</h2><p>{EN_PARAS[2]}</p>"
    f"<h2>Grind size</h2><p>{EN_PARAS[3]}</p>"
    "<ul><li>Coarse grind: smooth, easy to filter</li><li>Medium grind: faster, slightly bitter</li><li>Fine grind: muddy and bitter</li></ul>"
    f"<h2>Steeping time</h2><p>{EN_PARAS[4]}</p>"
    f"<h3>Filtering</h3><p>{EN_PARAS[5]}</p>"
    "<table><tr><th>Ratio</th><th>Use</th></tr><tr><td>1:8</td><td>Concentrate</td></tr><tr><td>1:15</td><td>Ready to drink</td></tr></table>"
    f"<h2>Troubleshooting</h2><p>{EN_PARAS[6]}</p><p>{EN_PARAS[7]}</p>"
)
EN_JSONLD = """{"@context":"https://schema.org","@type":"Article","headline":"How to Make Cold Brew Coffee at Home: A Complete Guide",
"author":{"@type":"Person","name":"Jane Doe"},"datePublished":"2026-03-03","dateModified":"2026-10-10",
"publisher":{"@type":"Organization","name":"Example Coffee Blog"}}"""

UK_PARAS = [
    "Кава — один із найпопулярніших напоїв у світі, і в Україні культура її приготування за останні роки помітно змінилася. Дедалі більше людей купують свіжообсмажені зерна та готують каву вдома, а не лише в кав'ярнях.",
    "Щоб приготувати смачну каву, варто почати з якісних зерен. Зверніть увагу на дату обсмаження: найкращий смак кава має протягом кількох тижнів після неї. Зберігайте зерна в щільно закритій банці подалі від світла, тепла та вологи.",
    "Помел потрібно підбирати під спосіб заварювання. Для еспресо потрібен дрібний помел, для фільтр-кави — середній, а для френч-пресу та холодного заварювання — грубий. Якщо кава гірчить, спробуйте зробити помел трохи грубішим.",
    "Вода становить понад дев'яносто відсотків чашки, тому її якість дуже важлива. Найкраще використовувати фільтровану воду з помірною мінералізацією. Оптимальна температура для заварювання — від дев'яноста до дев'яноста шести градусів.",
    "Пропорція кави та води визначає міцність напою. Для фільтр-кави зазвичай беруть шістдесят грамів кави на літр води. Записуйте, що саме ви змінюєте, і змінюйте лише один параметр за раз, щоб зрозуміти, як він впливає на смак.",
    "Не бійтеся експериментувати з різними сортами та країнами походження. Кава з Ефіопії часто має ягідні та квіткові ноти, а кава з Бразилії — горіхові та шоколадні. Саме так ви знайдете свій улюблений смак і навчитеся готувати каву, яка вам справді подобається.",
]
UK_BODY = (
    "<h1>Як приготувати смачну каву вдома: поради для початківців</h1>"
    '<p class="byline">Автор: Олена Коваленко · 12 вересня 2026</p>'
    f"<p>{UK_PARAS[0]}</p><h2>Вибір зерен</h2><p>{UK_PARAS[1]}</p>"
    f"<h2>Помел</h2><p>{UK_PARAS[2]}</p><h2>Вода і температура</h2><p>{UK_PARAS[3]}</p>"
    f"<h2>Пропорції</h2><p>{UK_PARAS[4]}</p><p>{UK_PARAS[5]}</p>"
)
UK_JSONLD = """{"@context":"https://schema.org","@type":"NewsArticle","headline":"Як приготувати смачну каву вдома: поради для початківців",
"author":{"@type":"Person","name":"Олена Коваленко"},"datePublished":"2026-09-12"}"""

RU_PARAS = [
    "Кофе — один из самых популярных напитков в мире. Чтобы приготовить вкусный кофе дома, нужно выбрать свежие зёрна, правильно их смолоть и использовать хорошую воду.",
    "Для эспрессо нужен мелкий помол, для фильтра — средний, а для френч-пресса — крупный. Если кофе горчит, попробуйте сделать помол крупнее и немного сократить время заваривания.",
    "Вода составляет больше девяноста процентов чашки, поэтому её качество очень важно. Лучше всего использовать фильтрованную воду с умеренной минерализацией и температурой около девяноста двух градусов.",
    "Пропорция кофе и воды определяет крепость напитка. Обычно берут шестьдесят граммов кофе на литр воды. Меняйте только один параметр за раз и записывайте результат, чтобы понять, что влияет на вкус.",
] * 2

LISTING_BODY = "<h1>Category: Coffee</h1>" + "".join(
    f'<div class="post-card"><h2><a href="https://example-coffee.test/post-{i}">Coffee post number {i} about brewing</a></h2>'
    f'<p><a href="https://example-coffee.test/post-{i}">Read more about coffee post {i}</a></p></div>'
    for i in range(40)
)

CHALLENGE = """<!DOCTYPE html><html><head><title>Just a moment...</title>
<meta name="robots" content="noindex,nofollow"></head><body>
<div id="challenge-running">Checking if the site connection is secure</div>
<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/jsch/v1"></script></body></html>"""

PAYWALL_BODY = (
    "<h1>The Economics of Specialty Coffee</h1>"
    "<p>Specialty coffee prices rose sharply this year, and roasters are rethinking their margins. "
    "Here is what that means for the cup you buy every morning.</p>"
    '<div class="paywall">Subscribe to continue reading. Already a subscriber? Log in.</div>'
)
PAYWALL_LD = '{"@context":"https://schema.org","@type":"NewsArticle","isAccessibleForFree":"False","hasPart":{"@type":"WebPageElement","isAccessibleForFree":"False","cssSelector":".paywall"}}'

SHORT_BODY = "<h1>Quick tip: rinse your filter</h1><p>Rinse paper filters with hot water before brewing to remove papery taste and preheat the brewer. It takes ten seconds and makes a noticeable difference to the flavour of the final cup.</p>"


RU_PAIR_PARAS = [
    "Кофе — один из самых популярных напитков в Украине. Всё больше людей покупают свежеобжаренные зёрна и готовят кофе дома, а не только в кофейнях.",
    "Чтобы приготовить вкусный кофе, начните с качественных зёрен. Обратите внимание на дату обжарки: лучший вкус кофе имеет в течение нескольких недель после неё. Храните зёрна в плотно закрытой банке вдали от света, тепла и влаги.",
    "Помол нужно подбирать под способ заваривания. Для эспрессо нужен мелкий помол, для фильтр-кофе — средний, а для френч-пресса и холодного заваривания — крупный. Если кофе горчит, попробуйте сделать помол немного крупнее.",
    "Вода составляет более девяноста процентов чашки, поэтому её качество очень важно. Лучше всего использовать фильтрованную воду с умеренной минерализацией. Оптимальная температура для заваривания — от девяноста до девяноста шести градусов.",
    "Пропорция кофе и воды определяет крепость напитка. Для фильтр-кофе обычно берут шестьдесят граммов кофе на литр воды. Записывайте, что именно вы меняете, и меняйте только один параметр за раз.",
    "Не бойтесь экспериментировать с разными сортами и странами происхождения. Кофе из Эфиопии часто имеет ягодные и цветочные ноты, а кофе из Бразилии — ореховые и шоколадные. Так вы найдёте свой любимый вкус.",
]


def hreflang(uk: str, ru: str) -> str:
    return (f'<link rel="alternate" hreflang="uk" href="{uk}">'
            f'<link rel="alternate" hreflang="ru" href="{ru}">'
            f'<link rel="alternate" hreflang="x-default" href="{uk}">')  # fmt: skip


UK_URL = "https://kava-site.com.ua/statti/yak-pryhotuvaty-kavu"
RU_URL = "https://kava-site.com.ua/ru/statti/yak-pryhotuvaty-kavu"


def main() -> None:
    files = {
        "article_en.html": page(
            "How to Make Cold Brew Coffee at Home: A Complete Guide",
            EN_BODY,
            canonical="https://example-coffee.test/cold-brew-guide",
            jsonld=EN_JSONLD,
        ),
        # Same article syndicated on another site with small edits -> near-duplicate.
        "article_en_dup.html": page(
            "Cold Brew Coffee at Home - Complete Guide",
            EN_BODY.replace("In this guide we walk through", "Below we explain").replace(
                "Finally, choose", "Lastly, pick"
            ),
            canonical="https://syndicated.test/cold-brew",
            jsonld=EN_JSONLD,
        ),
        "article_uk.html": page(
            "Як приготувати смачну каву вдома: поради для початківців",
            UK_BODY,
            lang="uk",
            canonical="https://kava-blog.test/yak-pryhotuvaty-kavu",
            jsonld=UK_JSONLD,
        ),
        "article_ru.html": page(
            "Как приготовить вкусный кофе дома",
            "<h1>Как приготовить вкусный кофе дома</h1>" + "".join(f"<p>{p}</p>" for p in RU_PARAS),
            lang="ru",
        ),
        "listing.html": page("Category: Coffee", LISTING_BODY, chrome=False),
        "challenge.html": CHALLENGE,
        "paywall.html": page("The Economics of Specialty Coffee", PAYWALL_BODY, jsonld=PAYWALL_LD),
        "short.html": page("Quick tip: rinse your filter", SHORT_BODY),
        # Same article on a Ukrainian site in uk and ru, linked with hreflang.
        "pair_uk.html": page(
            "Як приготувати смачну каву вдома: поради для початківців",
            UK_BODY,
            lang="uk",
            canonical=UK_URL,
            jsonld=UK_JSONLD,
            head_extra=hreflang(UK_URL, RU_URL),
        ),
        "pair_ru.html": page(
            "Как приготовить вкусный кофе дома: советы для начинающих",
            "<h1>Как приготовить вкусный кофе дома: советы для начинающих</h1>"
            + "".join(f"<p>{p}</p>" for p in RU_PAIR_PARAS),
            lang="ru",
            canonical=RU_URL,
            head_extra=hreflang(UK_URL, RU_URL),
        ),
        # No machine-readable date: only "Опубліковано: 5 березня 2026 р." in the byline.
        "textdate_uk.html": page(
            "Як обрати кавомолку",
            "<h1>Як обрати кавомолку</h1>"
            '<div class="post-meta"><span class="post-date">Опубліковано: 5 березня 2026 р.</span></div>'
            + "".join(f"<p>{p}</p>" for p in UK_PARAS),
            lang="uk",
        ),
    }
    for name, content in files.items():
        (HERE / name).write_text(content, encoding="utf-8")
        print("wrote", name)


if __name__ == "__main__":
    main()
