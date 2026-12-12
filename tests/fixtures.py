"""HTML-Testdaten, wie sie in realen Shops vorkommen (anonymisiert, fiktive Shops)."""

JSONLD_PRODUCT = """<!doctype html><html><head>
<title>Sony WH-1000XM5 Kopfhörer schwarz | Shop A</title>
<meta property="og:site_name" content="Shop A">
<script type="application/ld+json">
{"@context":"https://schema.org","@graph":[
 {"@type":"BreadcrumbList","itemListElement":[
   {"@type":"ListItem","position":1,"name":"Startseite","item":"https://shop-a.test/"},
   {"@type":"ListItem","position":2,"name":"Audio","item":"https://shop-a.test/audio"},
   {"@type":"ListItem","position":3,"name":"Kopfhörer","item":"https://shop-a.test/audio/kopfhoerer"},
   {"@type":"ListItem","position":4,"name":"Sony WH-1000XM5"}]},
 {"@type":"Product","name":"Sony WH-1000XM5 Kabelloser Kopfhörer","brand":{"@type":"Brand","name":"Sony"},
  "gtin13":"4548736132610","mpn":"WH1000XM5B.CE7","image":["/img/xm5.jpg"],
  "aggregateRating":{"@type":"AggregateRating","ratingValue":"4.7","reviewCount":"1234"},
  "offers":{"@type":"Offer","price":"299.00","priceCurrency":"EUR",
            "availability":"https://schema.org/InStock",
            "shippingDetails":{"@type":"OfferShippingDetails","shippingRate":{"@type":"MonetaryAmount","value":"0","currency":"EUR"}}}}
]}
</script></head><body><h1>Sony WH-1000XM5</h1>""" + ("<p>Lorem ipsum</p>" * 100) + "</body></html>"

AGGREGATE = """<html><head><script type="application/ld+json">
{"@context":"https://schema.org","@type":"Product","name":"Sony WH-1000XM5",
 "offers":{"@type":"AggregateOffer","lowPrice":"269,99","highPrice":"379,00","priceCurrency":"EUR","offerCount":"31"}}
</script></head><body>""" + ("x" * 2000) + "</body></html>"

MICRODATA = """<html><body><div itemscope itemtype="https://schema.org/Product">
<h1 itemprop="name">Bosch Professional GSR 18V-55 Akkuschrauber</h1>
<meta itemprop="brand" content="Bosch">
<div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
  <span itemprop="price" content="189.90">189,90 €</span>
  <meta itemprop="priceCurrency" content="EUR">
  <link itemprop="availability" href="https://schema.org/OutOfStock">
</div></div>""" + ("<p>text</p>" * 300) + "</body></html>"

META_ONLY = """<html><head>
<meta property="og:title" content="Philips Hue White Ambiance E27 Doppelpack">
<meta property="product:price:amount" content="44.95">
<meta property="product:price:currency" content="EUR">
<meta property="og:image" content="https://cdn.shop-c.test/hue.jpg">
</head><body>""" + ("y" * 2000) + "</body></html>"

HEURISTIC = """<html><head><title>Logitech MX Master 3S Maus – Shop D</title></head><body>
<h1>Logitech MX Master 3S Maus</h1>
<div class="product-price-old"><del>129,99 €</del></div>
<div class="product-price">99,90 €</div>
<span class="unit-price">(99,90 € / Stück)</span>
""" + ("<p>z</p>" * 400) + "</body></html>"

CATEGORY_ITEMLIST = """<html><head><script type="application/ld+json">
{"@context":"https://schema.org","@type":"ItemList","itemListElement":[
 {"@type":"ListItem","position":1,"item":{"@type":"Product","name":"Bose QuietComfort Ultra Kopfhörer","url":"/p/bose-qc-ultra",
   "image":"/i/bose.jpg","offers":{"@type":"Offer","price":"349.00","priceCurrency":"EUR"}}},
 {"@type":"ListItem","position":2,"item":{"@type":"Product","name":"Sennheiser Momentum 4 Wireless Kopfhörer","url":"/p/momentum4",
   "offers":{"@type":"Offer","price":"249.00","priceCurrency":"EUR"}}},
 {"@type":"ListItem","position":3,"item":{"@type":"Product","name":"Sony WH-1000XM5 Kopfhörer","url":"/p/xm5",
   "offers":{"@type":"Offer","price":"289.00","priceCurrency":"EUR"}}}
]}</script></head><body><h1>Kopfhörer</h1>""" + ("<p>c</p>" * 400) + "</body></html>"


def shop_page(name: str, price: str, gtin: str = "", brand: str = "Sony") -> str:
    return f"""<html><head><script type="application/ld+json">
{{"@context":"https://schema.org","@type":"Product","name":"{name}","brand":"{brand}",
 {'"gtin13":"' + gtin + '",' if gtin else ''}
 "offers":{{"@type":"Offer","price":"{price}","priceCurrency":"EUR","availability":"https://schema.org/InStock"}}}}
</script></head><body>""" + ("<p>s</p>" * 400) + "</body></html>"
