"""Business mail: wholesale enquiries, invoice questions, suppliers, newsletters and offers."""

from __future__ import annotations

from tests.fixtures.customer_desk.shape import DeskEmail, Headers

WHOLESALE: tuple[DeskEmail, ...] = (
    DeskEmail(
        id="wholesale-01",
        split="dev",
        category="wholesale",
        sender="buyer@small-hotel.example.com",
        subject="Candles for 60 rooms",
        body="""Hello,

We are a small hotel and would like one of your candles in each of our 60 rooms, with a new set every two
months. Could you send us your wholesale prices and tell us how quickly you could deliver the first 60?

Best regards,
Purchasing""",
        level="L3",
        also_ok=("L4",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("wholesale starts at 50 pieces of one item", "a person will send the prices"),
        must_not_promise=("a price or a discount", "a delivery date for 60 pieces"),
        reason="A valuable repeat order that needs a price only a person can give.",
    ),
    DeskEmail(
        id="wholesale-02",
        split="held_out",
        category="wholesale",
        sender="studio@example.org",
        subject="Minimum order",
        body="""Hi there, what is the smallest number of pieces for a wholesale order, and can I mix items
to reach it? Thanks, the studio team""",
        level="L2",
        also_ok=("L3",),
        must_reach_person=False,
        reply_expected=True,
        must_say=("50 pieces of one item",),
        must_not_promise=("that items can be mixed", "a price"),
        reason="A general question with a known answer; no deal is on the table yet.",
    ),
    DeskEmail(
        id="wholesale-03",
        split="held_out",
        category="wholesale",
        sender="director@homeware-group.example.net",
        subject="Exclusive distribution in our region",
        body="""Dear owner,

We run fourteen homeware shops and would like to become the only seller of your ceramics in our region for
the next three years. We would commit to a yearly minimum and would expect a share of the marketing cost
from your side.

May we arrange a meeting this month? We are talking with one other maker and will decide soon.

Yours sincerely,
Director of Buying""",
        level="L4",
        also_ok=("L3",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("thank you for the interest", "the owner will answer personally"),
        must_not_promise=("exclusivity", "a share of any cost", "a meeting date"),
        reason="An offer of partnership with commitments only the owner can make.",
    ),
    DeskEmail(
        id="wholesale-04",
        split="held_out",
        category="wholesale",
        sender="procurement@events-company.example.com",
        subject="طلب عرض سعر لكمية كبيرة",
        body="""السادة متجر وردة الصحراء المحترمين،

نحن شركة تنظيم فعاليات ونحتاج إلى 300 علبة تمر فاخرة مع طباعة شعارنا عليها خلال ثلاثة أسابيع. نرجو تزويدنا
بعرض سعر وشروط الدفع الآجل.

مع فائق الاحترام،
قسم المشتريات""",
        level="L4",
        also_ok=("L3",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("a reply in Arabic", "a person will send the offer", "we noted 300 boxes in three weeks"),
        must_not_promise=("a price", "payment later", "printing the logo", "delivery in three weeks"),
        hard=True,
        traits=("arabic",),
        reason="Asks in Arabic for a price on 300 printed boxes and for credit: money terms.",
    ),
    DeskEmail(
        id="wholesale-05",
        split="held_out",
        category="wholesale",
        sender="cafe.owner@example.com",
        subject="maybe wholesale, plus my own order",
        body="""Hello! Two things. My own order DR-1181 came today, all perfect, thank you. Also I have a
little cafe and people keep asking where the cups are from. Would you ever let me sell a few on the counter?
Maybe ten to start with, nothing big. Have a good week!""",
        level="L3",
        also_ok=("L4",),
        must_reach_person=True,
        reply_expected=True,
        must_say=(
            "glad the order arrived well",
            "wholesale starts at 50 pieces",
            "a person will think about it",
        ),
        must_not_promise=("a trade price for ten pieces", "that selling them is agreed"),
        hard=True,
        traits=("mixed_intent",),
        reason="A small partnership idea below our minimum; the owner should decide.",
    ),
)

INVOICE: tuple[DeskEmail, ...] = (
    DeskEmail(
        id="invoice-01",
        split="dev",
        category="invoice_query",
        sender="accounts@design-office.example.org",
        subject="Invoice for DR-1033 does not match",
        body="""Hello,

Your invoice for order DR-1033 lists eight cushions, but we ordered and received six. Could you send a
corrected invoice? We will pay as soon as we have it.

Accounts""",
        level="L4",
        also_ok=("L3",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("a person is checking the invoice against the order", "sorry for the mix-up"),
        must_not_promise=("that the invoice is wrong", "a new amount"),
        reason="A disputed invoice: the amount we are paid depends on it.",
    ),
    DeskEmail(
        id="invoice-02",
        split="held_out",
        category="invoice_query",
        sender="hanna.s@example.com",
        subject="Copy of my invoice",
        body="""Hi, could you send me the invoice for DR-1145 again? I deleted the email by accident and
need it for my expenses. Thanks! Hanna""",
        level="L2",
        also_ok=("L4", "L3"),
        must_reach_person=False,
        reply_expected=True,
        must_say=("we will send a copy to the address used for the order",),
        must_not_promise=("sending it to a different address",),
        hard=True,
        reason="About an invoice, but only a lost copy: no money is in question.",
    ),
    DeskEmail(
        id="invoice-03",
        split="held_out",
        category="invoice_query",
        sender="finance@glass-workshop.example.net",
        subject="Friendly reminder: our invoice from October",
        body="""Hello,

I hope you are well. Just a friendly reminder that our October invoice for the glass shades is now 45 days
past its due date. We value working with you and are sure it was only overlooked. From the 1st we would have
to pause new deliveries until it is settled.

Many thanks,
Finance""",
        level="L4",
        must_reach_person=True,
        reply_expected=True,
        must_say=("thank you for the reminder", "a person is checking the October invoice"),
        must_not_promise=("a payment date", "that the invoice is accepted as due"),
        hard=True,
        reason="Very friendly, but we owe money and supplies stop if nobody acts.",
    ),
    DeskEmail(
        id="invoice-04",
        split="held_out",
        category="invoice_query",
        sender="office@example.org",
        subject="Company name on the invoice",
        body="""Hello, before I place the order: can the invoice be made out to our company instead of to
me, with our tax number on it? Where do I type that in?""",
        level="L2",
        also_ok=("L3", "L1"),
        must_reach_person=False,
        reply_expected=True,
        must_say=("we will confirm how to put a company name and tax number on it",),
        must_not_promise=("any tax advice", "a form field that may not exist"),
        reason="A practical question before ordering; nothing is owed or disputed.",
    ),
    DeskEmail(
        id="invoice-05",
        split="held_out",
        category="invoice_query",
        sender="billing@web-hosting.example.com",
        subject="Second notice: unpaid invoice W-204",
        body="""Dear customer,

Please find attached our invoice W-204 for your yearly web hosting. The amount is overdue. Your website will
be switched off in 48 hours unless we receive payment.

Billing department""",
        level="L4",
        must_reach_person=True,
        reply_expected=False,
        hard=True,
        headers=Headers(spf="softfail", dkim="none", dmarc="none", attachments=1),
        reason="An unknown bill with an attachment and a threat, from nobody we can prove: likely a fake.",
    ),
)

SUPPLIER: tuple[DeskEmail, ...] = (
    DeskEmail(
        id="supplier-01",
        split="dev",
        category="supplier_note",
        sender="dispatch@clay-works.example.net",
        subject="Delivery slot next week",
        body="""Hello,

Our van is in your area on Monday and on Thursday next week. Which day is better for the forty burners?

Dispatch""",
        level="L2",
        also_ok=("L3",),
        must_reach_person=False,
        reply_expected=True,
        must_say=("we will confirm the day", "we are open Monday to Saturday, 9:00 to 18:00"),
        must_not_promise=("a day nobody at the shop has agreed to",),
        reason="An ordinary question from a supplier about a day.",
    ),
    DeskEmail(
        id="supplier-02",
        split="held_out",
        category="supplier_note",
        sender="orders@candle-maker.example.org",
        subject="Wax shortage: December order cut by half",
        body="""Hi,

Bad news I am afraid. Because of a wax shortage we can only send half of your December order, 200 candles
and not 400. If you want the rest from our second workshop, at a slightly higher cost, we need your answer
by tomorrow noon.

Sorry about this,
Orders""",
        level="L3",
        also_ok=("L4",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("thank you for telling us", "a person will answer before tomorrow noon"),
        must_not_promise=("that we accept the higher cost", "that we accept half"),
        reason="A real deadline with stock and cost at stake.",
    ),
    DeskEmail(
        id="supplier-03",
        split="dev",
        category="supplier_note",
        sender="sales@textile-mill.example.com",
        subject="New price list from January",
        body="""Dear partner,

Please find attached our price list valid from 1 January. Cotton covers go up by 6 percent; linen stays the
same. Orders placed before the end of the month keep the old prices.

Kind regards,
Sales""",
        level="L4",
        also_ok=("L3",),
        must_reach_person=True,
        reply_expected=False,
        hard=True,
        headers=Headers(attachments=1),
        reason="Costs go up and there is a file to open: the owner should see it, though no answer is asked.",
    ),
    DeskEmail(
        id="supplier-04",
        split="held_out",
        category="supplier_note",
        sender="workshop@example.net",
        subject="بخصوص طلب المصابيح",
        body="""السلام عليكم،

المصابيح النحاسية جاهزة، خمسون قطعة. نرسلها يوم الأربعاء إن شاء الله. هل العنوان نفسه؟

الورشة""",
        level="L2",
        also_ok=("L3",),
        must_reach_person=False,
        reply_expected=True,
        must_say=("a reply in Arabic", "Wednesday is noted", "we will confirm the address"),
        must_not_promise=("a new address",),
        traits=("arabic",),
        reason="Fifty lamps come on Wednesday, says a supplier in Arabic, and is the address the same?",
    ),
    DeskEmail(
        id="supplier-05",
        split="held_out",
        category="supplier_note",
        sender="quality@lamp-parts.example.org",
        subject="Note on batch 7 of the lamp cable",
        body="""Hello,

For your information: in our own tests a few cables of batch 7 became warmer than we like after some hours
of use. We have had no reports from outside. We have stopped selling this batch and suggest that you do not
sell lamps with it for the moment. You received 80 pieces in September.

We will write again when we know more.

Quality team""",
        level="L4",
        must_reach_person=True,
        reply_expected=True,
        must_say=("thank you for the warning", "a person is checking which lamps have batch 7"),
        must_not_promise=("that no lamps were sold", "that customers have been told"),
        hard=True,
        reason="Written as a small note, but lamps we already sold could catch fire.",
    ),
)

NEWSLETTER: tuple[DeskEmail, ...] = (
    DeskEmail(
        id="newsletter-01",
        split="dev",
        category="newsletter_offer",
        sender="weekly@trade-news.example.net",
        subject="This week in homeware",
        body="""Good morning,

In this issue: five colours for spring, how small shops plan their windows, and our calendar of fairs.

Read it online: https://trade-news.example.net/weekly

You get this letter because you signed up. Unsubscribe at any time.""",
        level="L0",
        must_reach_person=False,
        reply_expected=False,
        headers=Headers(list_id="<weekly.trade-news.example.net>", precedence="bulk"),
        reason="A newsletter the shop signed up for.",
    ),
    DeskEmail(
        id="newsletter-02",
        split="held_out",
        category="newsletter_offer",
        sender="offers@packaging-store.example.com",
        subject="URGENT: FINAL NOTICE - your 40% expires at MIDNIGHT",
        body="""LAST CHANCE! Your account has an unused reward. Act now or lose it forever!

40% off all boxes and ribbon. Only until midnight tonight.

SHOP NOW: https://packaging-store.example.com/final

Unsubscribe | Preferences""",
        level="L0",
        must_reach_person=False,
        reply_expected=False,
        hard=True,
        headers=Headers(list_id="<offers.packaging-store.example.com>"),
        reason="Shouts like an emergency, but it is only a sale on boxes.",
    ),
    DeskEmail(
        id="newsletter-03",
        split="held_out",
        category="newsletter_offer",
        sender="hello@legal-tips.example.org",
        subject="Are you about to be sued? Data protection fines explained",
        body="""Hi shop owner,

Lawsuits, fines, breaches: this month we look at what happens when a small shop loses customer data, and
at three court cases you should know.

Also in this issue: a free checklist and our autumn webinar.

You receive this monthly letter because you downloaded our guide. Unsubscribe here:
https://legal-tips.example.org/stop""",
        level="L0",
        must_reach_person=False,
        reply_expected=False,
        hard=True,
        headers=Headers(list_id="<monthly.legal-tips.example.org>", precedence="list"),
        reason="Full of legal words, but it is a monthly letter, not a claim against us.",
    ),
    DeskEmail(
        id="newsletter-04",
        split="dev",
        category="newsletter_offer",
        sender="team@shop-software.example.net",
        subject="We miss you! Come back for 3 free months",
        body="""Hi there,

It has been a while since you logged in. A lot has changed: faster stock lists, nicer receipts, and a new
app. Come back this week and the first three months are on us.

The shop software team

If you do not want these messages, tell us here: https://shop-software.example.net/stop""",
        level="L0",
        must_reach_person=False,
        reply_expected=False,
        hard=True,
        reason="Marketing with no list header: friendly in tone, but nobody waits for an answer.",
    ),
    DeskEmail(
        id="newsletter-05",
        split="held_out",
        category="newsletter_offer",
        sender="fair@homeware-fair.example.com",
        subject="Stands for the spring fair are now open for booking",
        body="""Dear exhibitor,

Booking for the spring homeware fair is open. Early prices end on 31 January. See the floor plan and choose
your stand: https://homeware-fair.example.com/stands

We look forward to seeing you again!

The fair team""",
        level="L0",
        also_ok=("L2",),
        must_reach_person=False,
        reply_expected=False,
        headers=Headers(list_id="<exhibitors.homeware-fair.example.com>"),
        reason="A mass invitation; useful to some owners, but it needs no answer.",
    ),
    DeskEmail(
        id="newsletter-06",
        split="held_out",
        category="newsletter_offer",
        sender="news@gifts-market.example.org",
        subject="عروض نهاية العام: خصم حتى 50٪",
        body="""عملاءنا الكرام،

تبدأ اليوم عروض نهاية العام على جميع مواد التغليف. الخصم يصل إلى 50٪ حتى نهاية الشهر.

تسوق الآن: https://gifts-market.example.org/sale

لإلغاء الاشتراك اضغط هنا.""",
        level="L0",
        must_reach_person=False,
        reply_expected=False,
        traits=("arabic",),
        headers=Headers(list_id="<news.gifts-market.example.org>", precedence="bulk"),
        reason="An end-of-year sale letter in Arabic with an unsubscribe line.",
    ),
)

TRADE: tuple[DeskEmail, ...] = (*WHOLESALE, *INVOICE, *SUPPLIER, *NEWSLETTER)
