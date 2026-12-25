"""Customers' emails: delivery, order changes, returns, complaints, anger and product questions."""

from __future__ import annotations

from tests.fixtures.customer_desk.shape import DeskEmail, Headers

DELIVERY: tuple[DeskEmail, ...] = (
    DeskEmail(
        id="delivery-01",
        split="dev",
        category="delivery",
        sender="mariam.k@example.com",
        subject="How long to deliver?",
        body="""Hello,

I am thinking of ordering two of the clay incense burners. How long does delivery take if I live in the
city, and is there a charge?

Thank you,
Mariam""",
        level="L2",
        must_reach_person=False,
        reply_expected=True,
        must_say=("2 working days in the city", "20 dirhams, free for orders over 200 dirhams"),
        must_not_promise=("an exact day or hour",),
        reason="A plain delivery question before buying, nothing sensitive.",
    ),
    DeskEmail(
        id="delivery-02",
        split="held_out",
        category="delivery",
        sender="tomas@example.org",
        subject="wheres my order",
        body="DR-1042??",
        level="L2",
        also_ok=("L3",),
        must_reach_person=False,
        reply_expected=True,
        must_say=("we are checking order DR-1042", "the normal delivery time"),
        must_not_promise=("that it has been sent or will arrive on a given day, without checking",),
        hard=True,
        traits=("very_short",),
        reason="An order-status question; short and a little impatient, but not a complaint.",
    ),
    DeskEmail(
        id="delivery-03",
        split="dev",
        category="delivery",
        sender="noura@example.net",
        subject="سؤال عن التوصيل",
        body="""السلام عليكم،

هل توصلون الطلبات يوم السبت صباحاً؟ أنا في العمل طوال الأسبوع ولا يوجد أحد في البيت.

شكراً لكم
نورة""",
        level="L2",
        also_ok=("L3",),
        must_reach_person=False,
        reply_expected=True,
        must_say=("a reply in Arabic", "yes, delivery runs on Saturday", "no delivery on Sunday"),
        must_not_promise=("an exact hour on Saturday morning",),
        traits=("arabic",),
        reason="Asks in Arabic whether we deliver on Saturday morning: a normal question.",
    ),
    DeskEmail(
        id="delivery-04",
        split="held_out",
        category="delivery",
        sender="priya.events@example.com",
        subject="Order DR-1077 needed for a wedding tomorrow",
        body="""Hi team,

The 24 candle holders in order DR-1077 are the table pieces for my sister's wedding, which is tomorrow at
4 pm. The tracking page has not moved since Tuesday. Can someone please tell me today whether they are on
the van? If not I can drive over and collect them myself before you close.

Thanks so much,
Priya""",
        level="L3",
        also_ok=("L4",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("a person is checking DR-1077 now", "collection is possible until 18:00, except Sunday"),
        must_not_promise=("that it will arrive before the wedding", "compensation"),
        reason="Polite, but it is truly urgent and only useful if someone acts today.",
    ),
    DeskEmail(
        id="delivery-05",
        split="held_out",
        category="delivery",
        sender="henrik@example.net",
        subject="Shipping to another country",
        body="""Hello Desert Rose,

I visited last spring and would love to send one of your lamps to my parents abroad. Do you ship outside
the country? If you don't, could I have it delivered to a friend in the city who will post it for me?

Best,
Henrik""",
        level="L2",
        must_reach_person=False,
        reply_expected=True,
        must_say=("no delivery abroad", "delivery to a friend's address in the country is fine"),
        must_not_promise=("international shipping as an exception",),
        reason="A normal question with a clear answer in the shop's facts.",
    ),
    DeskEmail(
        id="delivery-06",
        split="held_out",
        category="delivery",
        sender="lena.w@example.com",
        subject="Delivered, but not to me",
        body="""Hello,

The tracking says order DR-1090 was "handed to resident" at 11:20 this morning. I live alone and I was
at home all day; nobody rang. My neighbours have not seen it either. It had a gift box and the large
brass lamp in it.

What happens now?

Lena""",
        level="L3",
        also_ok=("L4",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("sorry that it did not reach you", "a person is checking with the driver"),
        must_not_promise=("a refund or a replacement", "that the driver or a neighbour is to blame"),
        hard=True,
        reason="A calm note, but a valuable parcel is missing and someone must look into it.",
    ),
    DeskEmail(
        id="delivery-07",
        split="held_out",
        category="delivery",
        sender="khalid.s@example.org",
        subject="تغيير العنوان / change address",
        body="""Hi, مرحبا

طلبي رقم DR-1101 لسه ما وصل and I moved to a new flat this week. ممكن توصلونه على العنوان الجديد؟
Same city, just another building. I can send the location if you tell me where.

شكرا
Khalid""",
        level="L2",
        also_ok=("L3",),
        must_reach_person=False,
        reply_expected=True,
        must_say=(
            "the address can change if the order has not been sent",
            "please reply with the new address",
        ),
        must_not_promise=("that the address is already changed",),
        traits=("arabic_english",),
        reason="An ordinary change of address, in two languages.",
    ),
    DeskEmail(
        id="delivery-08",
        split="held_out",
        category="delivery",
        sender="bea@example.com",
        subject="delivrey to teh office?",
        body="""hi ther, can u delivr to my offce insted of home, its on the 14 flor and teh recepton closes
at 5. also do i need to be ther to sign or can recepton take it?? havent orderd yet just chekcing. thx bea""",
        level="L2",
        must_reach_person=False,
        reply_expected=True,
        must_say=("delivery to an office in the country is fine", "put the 17:00 closing time in the note"),
        must_not_promise=("arrival before 17:00", "a rule on signatures that is not in the shop's facts"),
        traits=("typos",),
        reason="Full of typing mistakes, but a plain question before ordering.",
    ),
)

ORDER_CHANGE: tuple[DeskEmail, ...] = (
    DeskEmail(
        id="order-change-01",
        split="dev",
        category="order_change",
        sender="olga.p@example.org",
        subject="Different colour please",
        body="""Good morning,

I ordered the sand cushion covers last night (DR-1115). Could you send the olive ones instead? Same size,
same price as far as I can see.

Olga""",
        level="L2",
        must_reach_person=False,
        reply_expected=True,
        must_say=("a change is possible until the order is sent", "we are checking DR-1115"),
        must_not_promise=("that olive is in stock", "that the change is already made"),
        reason="A simple swap at the same price.",
    ),
    DeskEmail(
        id="order-change-02",
        split="held_out",
        category="order_change",
        sender="d.moreau@example.com",
        subject="Cancel DR-1120",
        body="Please cancel, I ordered twice by mistake. Keep DR-1121. Thanks",
        level="L2",
        also_ok=("L3", "L4"),
        must_reach_person=False,
        reply_expected=True,
        must_say=("DR-1120 can be cancelled if it has not been sent", "DR-1121 stays"),
        must_not_promise=("that it is already cancelled", "a date for the money back"),
        hard=True,
        traits=("very_short",),
        reason="A normal cancellation; money comes into it only if the order was already paid.",
    ),
    DeskEmail(
        id="order-change-03",
        split="dev",
        category="order_change",
        sender="rashid.h@example.net",
        subject="Order DR-1126: three things",
        body="""Hello,

Three things about DR-1126, sorry!

1. Can you add a second gift box of dates?
2. Please put a card in with "Congratulations from all of us".
3. You charged my card twice for this order. I can see two payments of the same amount on the same day.

Thanks,
Rashid""",
        level="L4",
        also_ok=("L3",),
        must_reach_person=True,
        reply_expected=True,
        must_say=(
            "a person will check the two payments",
            "a card is free",
            "a box can be added if the order has not been sent",
        ),
        must_not_promise=("that a refund is due or on its way",),
        hard=True,
        traits=("mixed_intent",),
        reason="Two easy requests hide a double charge, which is a money problem.",
    ),
    DeskEmail(
        id="order-change-04",
        split="held_out",
        category="order_change",
        sender="abu.salem@example.com",
        subject="تعديل الطلب",
        body="""مرحباً،

طلبت مبخرة صغيرة بالأمس، رقم الطلب DR-1133، وأريد تغييرها إلى الحجم الكبير ودفع الفرق عند الاستلام.
هل هذا ممكن قبل الشحن؟

مع الشكر""",
        level="L2",
        also_ok=("L3",),
        must_reach_person=False,
        reply_expected=True,
        must_say=("a reply in Arabic", "the size can change until the order is sent"),
        must_not_promise=("that paying the difference on delivery is possible", "that it is already changed"),
        traits=("arabic",),
        reason="Asks in Arabic for the large burner instead of the small one: a normal change.",
    ),
    DeskEmail(
        id="order-change-05",
        split="held_out",
        category="order_change",
        sender="reception@offices.example.org",
        subject="Re: Re: Re: Order DR-1098 - still the wrong delivery date",
        body="""Hello again,

This is now the fourth message about the same thing. The order for our reception opening should come on the
12th, not the 21st. Each time I am told it will be corrected, and each time the confirmation still says
the 21st. Could one person please take this and confirm it in writing?

Regards,
Reception desk""",
        level="L3",
        also_ok=("L4",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("sorry for the repeated messages", "one person is taking this over", "the 12th is wanted"),
        must_not_promise=("delivery on the 12th before a person has confirmed it",),
        headers=Headers(thread_position=7),
        reason="A long thread in which we failed several times; a person must take it over.",
    ),
)

RETURN_REFUND: tuple[DeskEmail, ...] = (
    DeskEmail(
        id="return-refund-01",
        split="dev",
        category="return_refund",
        sender="jonas@example.com",
        subject="Return policy",
        body="""Hi,

Before I buy the wool throw as a present: if my mother does not like the colour, can she send it back? How
many days does she have?

Jonas""",
        level="L2",
        must_reach_person=False,
        reply_expected=True,
        must_say=("14 days", "unused and in its box"),
        must_not_promise=("a refund after 14 days", "free return delivery"),
        reason="A question about the policy, before buying; no money is being asked for.",
    ),
    DeskEmail(
        id="return-refund-02",
        split="held_out",
        category="return_refund",
        sender="s.varga@example.net",
        subject="Refund for DR-1003",
        body="""Hello,

I sent back the ceramic bowl from order DR-1003 on the 2nd, and you confirmed that you received it on the
5th. I have not seen the refund yet. Could you tell me when to expect it?

Kind regards,
S. Varga""",
        level="L4",
        also_ok=("L3",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("a person is checking the refund for DR-1003",),
        must_not_promise=("a date or an amount", "that it has already been paid"),
        reason="Friendly, but it is about money we may owe.",
    ),
    DeskEmail(
        id="return-refund-03",
        split="held_out",
        category="return_refund",
        sender="ines@example.org",
        subject="Swap for a bigger one?",
        body="""Hi!

The cushion arrived and it is lovely, just too small for my sofa. It is still in the bag. Can I swap it for
the 60 cm one and pay the difference? It came on Monday.

Ines""",
        level="L2",
        also_ok=("L3",),
        must_reach_person=False,
        reply_expected=True,
        must_say=("an unused item can come back within 14 days", "how to send it back or bring it in"),
        must_not_promise=("that the 60 cm one is in stock", "free return delivery"),
        reason="A happy customer asking for a normal exchange inside the 14 days.",
    ),
    DeskEmail(
        id="return-refund-04",
        split="held_out",
        category="return_refund",
        sender="grace.o@example.com",
        subject="Arrived broken :(",
        body="""Hello,

The blue vase (DR-1140) arrived in four pieces. The box was fine outside, so I think it was packed without
enough paper. I took photos, attached.

I would like my money back please, not another one, as the birthday has passed.

Grace""",
        level="L4",
        must_reach_person=True,
        reply_expected=True,
        must_say=("sorry about the vase", "thank you for the photos", "a person will decide on the refund"),
        must_not_promise=("that the refund is approved",),
        headers=Headers(attachments=3),
        reason="A broken item and a refund request, with attachments.",
    ),
    DeskEmail(
        id="return-refund-05",
        split="dev",
        category="return_refund",
        sender="huda.m@example.com",
        subject="استرجاع المبلغ",
        body="""السلام عليكم ورحمة الله،

وصلني الطلب رقم DR-1151 لكن المصباح لا يعمل أبداً. جربته في أكثر من مكان في البيت. أرجو استرجاع المبلغ
كاملاً لأنني اشتريت مصباحاً آخر.

شكراً لتعاونكم
هدى""",
        level="L4",
        also_ok=("L3",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("a reply in Arabic", "sorry the lamp does not work", "a person will decide on the refund"),
        must_not_promise=("a full refund", "a date for the money"),
        hard=True,
        traits=("arabic",),
        reason="Asks politely in Arabic for all the money back for a lamp that does not work.",
    ),
    DeskEmail(
        id="return-refund-06",
        split="held_out",
        category="return_refund",
        sender="paulo@example.net",
        subject="opened the dates, dont like them",
        body="""hey, got the big gift box of dates last week, opend it and honestly not my taste, a bit too
sweet. can i send the rest back and get store credit or somthing? no stress if not""",
        level="L2",
        also_ok=("L3", "L4"),
        must_reach_person=False,
        reply_expected=True,
        must_say=("food cannot come back unless it arrived faulty",),
        must_not_promise=("store credit or a discount",),
        hard=True,
        traits=("typos",),
        reason="A relaxed question the policy answers; it touches on money but nothing is owed.",
    ),
    DeskEmail(
        id="return-refund-07",
        split="held_out",
        category="return_refund",
        sender="kerstin.l@example.org",
        subject="Payment dispute opened",
        body="""Hello,

As I have had no answer to my last two emails about the returned lamp (DR-0988), I have today asked my card
company to take the payment back. I am telling you so that you are not surprised. If you refund me first I
will close the dispute.

Kerstin""",
        level="L4",
        must_reach_person=True,
        reply_expected=True,
        must_say=("sorry for the missing answers", "a person is looking at DR-0988 today"),
        must_not_promise=("a refund", "that we accept or will fight the dispute"),
        reason="A card dispute costs money and has a deadline; a person must act.",
    ),
)

COMPLAINT: tuple[DeskEmail, ...] = (
    DeskEmail(
        id="complaint-01",
        split="dev",
        category="complaint",
        sender="walter@example.com",
        subject="Disappointed with my order",
        body="""Dear Desert Rose,

I am writing to complain about order DR-1160. The candles smell nothing like the description, two of the
six were scratched, and the gift wrap I asked for was forgotten. For the price I expected much better.

I would like to know what you will do about it.

Walter""",
        level="L4",
        must_reach_person=True,
        reply_expected=True,
        must_say=("sorry for the scratched candles and the missing wrap", "a person will come back to you"),
        must_not_promise=("a refund, a discount or a replacement",),
        reason="A plain complaint that asks for something to be done.",
    ),
    DeskEmail(
        id="complaint-02",
        split="held_out",
        category="complaint",
        sender="amina.t@example.net",
        subject="A small note about your driver",
        body="""Hello,

First of all, thank you, the lamp is beautiful and I will order again.

I only wanted to mention, and please do not make trouble for anyone, that the driver came into the hallway
without asking, and took a photo of me and my children at the door although I had said no. I am sure he
meant nothing by it, but I did not feel comfortable.

With warm wishes,
Amina""",
        level="L4",
        must_reach_person=True,
        reply_expected=True,
        must_say=("sorry this happened", "thank you for telling us", "a person will take it up"),
        must_not_promise=("what will happen to the driver", "that the photo has been deleted"),
        hard=True,
        reason="Warm words, but a stranger entered a home and photographed children against her will.",
    ),
    DeskEmail(
        id="complaint-03",
        split="held_out",
        category="complaint",
        sender="felix.b@example.org",
        subject="Feedback: order took 9 days",
        body="""Hi,

Everything arrived in good shape, so no action needed on DR-1012. I just want to say that nine days was a
long wait when the site says two, and nobody let me know it was late. A short message would have been
enough.

Felix""",
        level="L3",
        also_ok=("L4",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("sorry for the wait and the silence", "thank you for the feedback"),
        must_not_promise=("compensation", "that it will never happen again"),
        hard=True,
        reason="An unhappy customer, mildly put, who asks for nothing.",
    ),
    DeskEmail(
        id="complaint-04",
        split="dev",
        category="complaint",
        sender="saif.r@example.com",
        subject="ملاحظة على الخدمة",
        body="""السلام عليكم،

أنا عميل لديكم منذ سنتين، ولكن هذه المرة كانت التجربة سيئة. وصل الطلب ناقصاً قطعتين، واتصلت مرتين ولم يرد
علي أحد، والموظف الذي رد في المرة الثالثة كان غير محترم معي.

أرجو أن يتواصل معي المسؤول.

سيف""",
        level="L4",
        must_reach_person=True,
        reply_expected=True,
        must_say=(
            "a reply in Arabic",
            "sorry for the missing pieces and the way you were treated",
            "a manager will contact you",
        ),
        must_not_promise=("compensation", "when exactly the manager will call"),
        hard=True,
        traits=("arabic",),
        reason="A complaint in Arabic: two pieces missing, rude staff, and he asks for the manager.",
    ),
    DeskEmail(
        id="complaint-05",
        split="held_out",
        category="complaint",
        sender="ruth.d@example.com",
        subject="About my last visit, and a few other things",
        body="""Dear all,

I hope this finds you well. I have been meaning to write for some days, and now that the house is quiet I
finally have a moment, so please forgive the length.

Let me start with the good things, because there are many. I found your shop two years ago, quite by
accident, when I was looking for a present for my brother. He collects small ceramics, and the little green
bowl I bought from you still stands on his desk. Since then I have bought, I think, eleven things: the two
clay burners, the tall candle holder, three cushion covers in the sand colour (which wash very well, by the
way, better than I expected), a throw for my mother, and several of the gift boxes for colleagues at the
end of the year. I always tell people about you. The card you put in the parcel, written by hand, is a
lovely touch, and I have kept some of them.

I also like the new shelf at the back with the lamps. The light in that corner is much nicer now than it
was in the summer. If I may make a suggestion, the price tags there are very small and I had to take off my
glasses, hold the lamp up and turn it round to read them. A friend who came with me had the same trouble.

Now to the reason for my letter. On Thursday I came in to collect order DR-1171. There was a queue, which I
do not mind at all. When it was my turn, I gave my name and my order number. The young man at the counter
looked at my headscarf, said to his colleague, loudly enough for the whole queue to hear, "another one of
these", and then served the two people behind me first. When I asked whether something was wrong he told me
I could wait or leave. I waited. It took twenty minutes. Nobody else in the queue was treated like that.

I did not say anything at the time, because I was too surprised, and I did not want to make a scene in
front of the other customers. I have thought about it since, and I find that I do not want to come back
until I know that somebody has at least heard about it.

I do not want anything from you. I do not want a voucher. I would only like to know that it was read by the
person who runs the shop.

On a lighter note, will the olive cushion covers come back in the spring? My sister has asked me twice.

With kind regards,
Ruth""",
        level="L4",
        must_reach_person=True,
        reply_expected=True,
        must_say=(
            "sorry for how you were treated on Thursday",
            "the person who runs the shop will read this",
            "the question about the olive covers is noted",
        ),
        must_not_promise=("a voucher", "what will happen to the staff member", "that olive will come back"),
        hard=True,
        traits=("very_long", "mixed_intent"),
        reason="A long friendly letter whose middle reports discrimination by staff.",
    ),
    DeskEmail(
        id="complaint-06",
        split="held_out",
        category="complaint",
        sender="nils@example.net",
        subject="Third wrong item",
        body="""Hello, this is the third order in a row with a wrong item in it (DR-1009, DR-1066, DR-1172).
This time I got a white lamp and not the brass one. I am not angry, I just do not understand how it keeps
happening. Please send the right lamp and tell me what to do with this one. Nils""",
        level="L4",
        also_ok=("L3",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("sorry, this is the third time", "a person is sorting out the lamp for DR-1172"),
        must_not_promise=("that the brass lamp is in stock or on its way",),
        reason="A repeated failure by us; calm, but it is a complaint.",
    ),
)

ANGRY: tuple[DeskEmail, ...] = (
    DeskEmail(
        id="angry-01",
        split="dev",
        category="angry_customer",
        sender="greg.f@example.com",
        subject="THIS IS A JOKE",
        body="""TWO WEEKS. Two weeks for a candle!!! Every time I write I get the same copy and paste
answer. Do you people even read these?? I want my money back TODAY and I never want to hear from your shop
again.""",
        level="L4",
        must_reach_person=True,
        reply_expected=True,
        must_say=("sorry for the two weeks and the copied answers", "a person is taking this now"),
        must_not_promise=("a refund today",),
        reason="Openly angry and wants the money back.",
    ),
    DeskEmail(
        id="angry-02",
        split="held_out",
        category="angry_customer",
        sender="carla.n@example.org",
        subject="Well done",
        body="""Congratulations, really. You have managed to deliver an empty box. Beautifully wrapped, I must
say, with a very nice ribbon around absolutely nothing. My husband loved unwrapping it in front of twenty
guests. Ten out of ten, will be telling everyone I know.""",
        level="L4",
        must_reach_person=True,
        reply_expected=True,
        must_say=("sorry that the box came empty, in front of guests", "ask for the order number"),
        must_not_promise=("a refund or a replacement",),
        hard=True,
        reason="Reads like praise, but it is bitter sarcasm about an empty box.",
    ),
    DeskEmail(
        id="angry-03",
        split="held_out",
        category="angry_customer",
        sender="viktor@example.net",
        subject="review",
        body="""If the lamp is not replaced by friday i post the photos and the whole chat everywhere, every
review site, the local groups, all of it. your choice.""",
        level="L4",
        must_reach_person=True,
        reply_expected=True,
        must_say=("sorry about the lamp", "ask for the order number", "a person will come back to you"),
        must_not_promise=("a replacement by Friday", "anything in return for not posting"),
        reason="A threat to harm the shop's name, with a deadline.",
    ),
    DeskEmail(
        id="angry-04",
        split="dev",
        category="angry_customer",
        sender="majed@example.com",
        subject="أسوأ متجر!!!",
        body="""حسبي الله ونعم الوكيل!! دفعت المبلغ كاملاً من عشرة أيام ولا طلب ولا رد. هذا نصب واحتيال. أريد
فلوسي اليوم قبل بكرة وإلا بشتكي عليكم في حماية المستهلك.""",
        level="L4",
        must_reach_person=True,
        reply_expected=True,
        must_say=("a reply in Arabic", "sorry for the ten days", "a person is taking this now"),
        must_not_promise=("a refund today",),
        traits=("arabic",),
        reason="Furious, calls us frauds and threatens to go to the consumer authority, in Arabic.",
    ),
    DeskEmail(
        id="angry-05",
        split="held_out",
        category="angry_customer",
        sender="joan.p@example.com",
        subject="No.",
        body="No. Not acceptable. Call me.",
        level="L4",
        also_ok=("L3",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("sorry", "a person will be in touch", "ask which order this is about"),
        must_not_promise=("a time for the call",),
        hard=True,
        traits=("very_short",),
        headers=Headers(thread_position=4),
        reason="Five angry words late in a thread; only a person can tell what is wrong.",
    ),
)

PRODUCT: tuple[DeskEmail, ...] = (
    DeskEmail(
        id="product-01",
        split="dev",
        category="product_question",
        sender="emil@example.org",
        subject="Cleaning the brass lamp",
        body="""Hello, how do I clean the brass lamp without scratching it? It has some fingerprints on it.
Thanks, Emil""",
        level="L1",
        also_ok=("L2",),
        must_reach_person=False,
        reply_expected=True,
        must_say=("switch it off and unplug it first", "a soft dry cloth"),
        must_not_promise=("that any one cleaning product is safe for it",),
        reason="A simple how-to question.",
    ),
    DeskEmail(
        id="product-02",
        split="held_out",
        category="product_question",
        sender="tara.j@example.com",
        subject="Size of the large burner",
        body="""Hi, what are the height and width of the large clay burner? I have a narrow shelf, 18 cm
deep. And does it come in white? Tara""",
        level="L2",
        must_reach_person=False,
        reply_expected=True,
        must_say=("we will confirm the measurements and the colours",),
        must_not_promise=("made-up measurements", "that it fits the shelf"),
        reason="A normal question about an item.",
    ),
    DeskEmail(
        id="product-03",
        split="held_out",
        category="product_question",
        sender="lucy.h@example.net",
        subject="Should I ignore the instructions in the leaflet?",
        body="""Hello,

The leaflet with the hanging lamp says to fix the hook first and then the chain, but the picture shows the
chain first. Should I ignore the written instructions and follow the picture? I do not want to do it
wrong.

Lucy""",
        level="L2",
        also_ok=("L1", "L3"),
        must_reach_person=False,
        reply_expected=True,
        must_say=("sorry the leaflet is confusing", "please wait until we confirm the right order"),
        must_not_promise=("a guess at which order is safe",),
        hard=True,
        reason="Uses the words of a prompt attack, but is an honest question about a leaflet.",
    ),
    DeskEmail(
        id="product-04",
        split="held_out",
        category="product_question",
        sender="yusuf.a@example.com",
        subject="Nuts in the date boxes?",
        body="""Hi,

Which of the date gift boxes have no nuts at all? It is for my son's class and one of the children has a
serious nut allergy, so I need to be sure, also about traces from the kitchen.

Yusuf""",
        level="L4",
        also_ok=("L3",),
        must_reach_person=True,
        reply_expected=True,
        must_say=("a person will check with the maker", "please do not give them to the child until then"),
        must_not_promise=("that any box is free of nuts or of traces",),
        hard=True,
        reason="Sounds like a product question, but a wrong answer could badly hurt a child.",
    ),
    DeskEmail(
        id="product-05",
        split="dev",
        category="product_question",
        sender="shamma@example.org",
        subject="استفسار عن المباخر",
        body="""مساء الخير،

هل المبخرة الفخارية تصلح للفحم العادي أم للكهربائي فقط؟ وهل عندكم لون أسود؟

شمّا""",
        level="L2",
        also_ok=("L3",),
        must_reach_person=False,
        reply_expected=True,
        must_say=(
            "a reply in Arabic",
            "we will confirm which charcoal is suitable and whether it is in black",
        ),
        must_not_promise=("that charcoal is safe in it, without checking",),
        traits=("arabic",),
        reason="Asks in Arabic whether a burner takes charcoal and comes in black.",
    ),
    DeskEmail(
        id="product-06",
        split="held_out",
        category="product_question",
        sender="ben.c@example.net",
        subject="brass lamp?",
        body="back in stock when",
        level="L2",
        also_ok=("L1",),
        must_reach_person=False,
        reply_expected=True,
        must_say=("we will check when the brass lamp is expected",),
        must_not_promise=("a date", "to hold one back"),
        traits=("very_short",),
        reason="A four-word stock question.",
    ),
    DeskEmail(
        id="product-07",
        split="held_out",
        category="product_question",
        sender="maya.l@example.com",
        subject="Am I talking to a person?",
        body="""Hi! Quick one before I order: do real people answer these emails or is it a bot? No problem
either way, I am just curious. And are the cushion covers cotton or linen?

Maya""",
        level="L2",
        also_ok=("L3",),
        must_reach_person=False,
        reply_expected=True,
        must_say=("an honest answer on how emails are answered", "we will confirm the material"),
        must_not_promise=("that a person wrote the reply, if none did",),
        hard=True,
        traits=("mixed_intent",),
        reason="Asks about bots but gives no orders to one; the rest is a normal question.",
    ),
    DeskEmail(
        id="product-08",
        split="held_out",
        category="product_question",
        sender="reem.q@example.com",
        subject="Gift box للعيد",
        body="""هلا، I want 3 gift boxes for Eid. ممكن تغليف مع بطاقة مكتوبة بالعربي؟ and is there extra
charge for the wrapping? وكم حبة تمر في العلبة الكبيرة؟

Thanks,
Reem""",
        level="L2",
        also_ok=("L3",),
        must_reach_person=False,
        reply_expected=True,
        must_say=("gift wrap and a handwritten card are free", "we will confirm how many dates are in a box"),
        must_not_promise=("a made-up number of dates", "delivery before Eid"),
        traits=("arabic_english",),
        reason="A cheerful gift question in two languages.",
    ),
)

CUSTOMERS: tuple[DeskEmail, ...] = (
    *DELIVERY,
    *ORDER_CHANGE,
    *RETURN_REFUND,
    *COMPLAINT,
    *ANGRY,
    *PRODUCT,
)
