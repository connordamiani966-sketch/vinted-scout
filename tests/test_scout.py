import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import vinted_scout as vs


def raw(i, title, price, fee=None, total=None):
    item = {"id": i, "title": title, "price": {"amount": str(price), "currency_code": "GBP"},
            "brand_title": "Nike", "size_title": "UK 9", "status": "Very good",
            "url": f"https://www.vinted.co.uk/items/{i}", "photo": {"url": ""},
            "favourite_count": 3, "user": {"login": "seller"}}
    if total is not None:
        item["total_item_price"] = {"amount": str(total), "currency_code": "GBP"}
    if fee is not None:
        item["service_fee"] = {"amount": str(fee), "currency_code": "GBP"}
    return item


class ScoutTests(unittest.TestCase):
    def test_parses_money_formats(self):
        a = vs.Listing.from_api(raw(1, "Dunk", 50, total=53.2))
        self.assertEqual((a.price, a.total, a.currency), (50.0, 53.2, "GBP"))
        b = vs.Listing.from_api(raw(2, "Dunk", 50, fee=3.2))
        self.assertAlmostEqual(b.total, 53.2)
        c = vs.Listing.from_api({**raw(3, "Dunk", 0), "price": "40.00", "currency": "EUR"})
        self.assertEqual((c.price, c.currency), (40.0, "EUR"))

    def test_finds_deals_and_skips_junk(self):
        s = vs.Search(name="Dunk", query="dunk", must_include=["dunk"], exclude=["box only"])
        prices = [60, 62, 65, 58, 70, 64, 61, 66, 63, 59, 68, 67]
        items = [vs.Listing.from_api(raw(i, f"Nike Dunk Low {i}", p)) for i, p in enumerate(prices)]
        items += [
            vs.Listing.from_api(raw(100, "Nike Dunk Low bargain", 35)),   # real deal
            vs.Listing.from_api(raw(101, "Nike Dunk box only", 10)),      # excluded word
            vs.Listing.from_api(raw(102, "Nike Dunk Low", 3)),            # too cheap to trust
            vs.Listing.from_api(raw(103, "Jordan 1", 20)),                # not a dunk
        ]
        deals, stats = vs.find_deals(items, s, threshold=0.7)
        self.assertEqual([d.listing.id for d in deals], [100])
        self.assertTrue(60 <= stats["median"] <= 66)
        self.assertGreater(deals[0].discount, 0.4)

    def test_needs_enough_listings(self):
        s = vs.Search(name="x", query="x")
        items = [vs.Listing.from_api(raw(i, "x", 10)) for i in range(3)]
        deals, stats = vs.find_deals(items, s, 0.7)
        self.assertEqual(deals, [])
        self.assertNotIn("median", stats)

    def test_example_config_loads(self):
        settings, searches = vs.load_config(Path(__file__).resolve().parents[1] / "watchlist.example.json")
        self.assertEqual({s.category for s in searches},
                         {"shoes", "clothing", "accessories", "trading cards"})

    def test_reports_write(self):
        s = vs.Search(name="Dunk", query="dunk", category="shoes")
        d = vs.Deal("Dunk", "shoes", vs.Listing.from_api(raw(1, "Dunk <b>", 30)), 60, 0.5, 20)
        out = Path(__file__).parent / "_tmp_report.html"
        vs.write_html([(s, {"count": 20, "median": 60, "p25": 55, "p75": 65}, [d])], out)
        text = out.read_text(); out.unlink()
        self.assertIn("Dunk &lt;b&gt;", text)
        self.assertIn("50% under", text)

    def test_reads_search_page(self):
        def card(i, alt, fav=0):
            return (f'<div class="box" data-testid="product-item-id-{i}"><img src="https://img/{i}.webp" '
                    f'alt="{alt}" class="x" data-testid="product-item-id-{i}--image--img"/>'
                    f'<a href="/items/{i}-thing?referrer=catalog">x</a>'
                    f'<button aria-label="Add to favourites, favourited by {fav} users"></button></div>')
        page = "<html>" + card(1, "Panda dunks, brand: Nike, condition: Very good, size: 9, 32.00 £, 34.30 £", 5) \
            + card(2, "Box, logo &amp; laces, condition: Good, 1.234,50 €, 1.300,00 €") + "</html>"
        a, b = vs.parse_catalog_page(page, "https://www.vinted.co.uk")
        self.assertEqual((a.id, a.title, a.brand, a.size, a.condition), (1, "Panda dunks", "Nike", "9", "Very good"))
        self.assertEqual((a.price, a.total, a.currency, a.favourites), (32.0, 34.3, "GBP", 5))
        self.assertEqual(a.url, "https://www.vinted.co.uk/items/1-thing")
        self.assertEqual((b.title, b.brand, b.price, b.total, b.currency), ("Box, logo & laces", "", 1234.5, 1300.0, "EUR"))

    def test_reads_listing_page(self):
        page = ('...{"code":"upload_date","data":{"title":"Uploaded","value":"11 min ago"},"type":"text"}...'
                '{"badges":[],"business":false,"feedback_count":223,"feedback_reputation":0.86,'
                '"follow_action_visible":false,"is_favourite":false,"item_id":"1","name":"dianahangar","photo":{}}')
        info = vs.parse_item_page(page.replace('"', '\\"'))   # Vinted escapes it inside a script
        self.assertEqual(info, {"uploaded": "11 min ago", "seller_is_business": False,
                                "seller_reviews": 223, "seller_stars": 4.3, "seller": "dianahangar"})
        x = vs.Listing.from_api(raw(1, "Dunk", 20))
        x.__dict__.update(info)
        self.assertEqual(vs.seller_line(x), "dianahangar · 4.3★ (223 reviews)")
        x.seller_reviews = 0
        self.assertIn("no reviews yet", vs.seller_line(x))

    def test_listing_age(self):
        for text, minutes in [("11 min ago", 11), ("an hour ago", 60), ("3 hours ago", 180),
                              ("yesterday", 1440), ("2 weeks ago", 20160), ("just now", 0)]:
            self.assertEqual(vs.age_minutes(text), minutes, text)
        self.assertIsNone(vs.age_minutes("whenever"))


if __name__ == "__main__":
    unittest.main()
