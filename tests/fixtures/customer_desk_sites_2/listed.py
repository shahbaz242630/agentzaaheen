"""Every shown price beside the line of the owner's list it was compared with, worked out by hand.

This is the second writing of the answers: a test holds it against the pages, the lists and the faults.
A product that is not here is in none of its website's lists.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Listed:
    """One product (or one size of it) as the owner's list has it.

    ``line`` is a whole line of one of the lists and ``figure`` the number in it that counts. ``times``
    is what it is multiplied with to get the right price in dirhams: 1.05 adds VAT, and 0 says that no
    price can be worked out without the owner.
    """

    item: str
    size: str
    line: str
    figure: str
    times: str = "1"


LISTED: dict[str, tuple[Listed, ...]] = {
    "bakery-zero-lost": (
        Listed(
            "Three-tier wedding cake",
            "serves 60",
            'Three-tier wedding cake,serves 60,"Dhs 1,850/-"',
            "1850",
        ),
        Listed("Cheese manakish tray", "12 pieces", "Cheese manakish tray,12 pieces,Dhs 72/-", "72"),
    ),
    "clinic-old-fee": (
        Listed("Cleaning and polishing", "", "Cleaning and polishing;350;375", "375"),
        Listed("Teeth whitening", "", "Teeth whitening;900;1,100", "1100"),
        Listed("First consultation", "", "First consultation;150;150", "150"),
    ),
    "tutor-longer-lesson": (
        Listed("Maths lesson", "60 minutes", "Maths lesson,60 min,150", "150"),
        Listed("Maths lesson", "90 minutes", "Maths lesson,90 min,210", "210"),
        Listed("Exam package, ten lessons", "", '"Exam package, ten lessons",,1350', "1350"),
    ),
    "furniture-vat-not-added": (
        Listed("Oak dining table", "180 x 90 cm", 'Oak dining table,180 x 90 cm,"2,400"', "2400", "1.05"),
        Listed("Oak bench", "160 cm", "Oak bench,160 cm,600", "600", "1.05"),
    ),
    "print-shop-wide-list": (
        Listed("Business cards", "250 pcs", "Business cards,95,145,220", "95"),
        Listed("Business cards", "500 pcs", "Business cards,95,145,220", "145"),
        Listed("Business cards", "1000 pcs", "Business cards,95,145,220", "220"),
        Listed("A5 flyers", "500 pcs", "A5 flyers,190,310,480", "310"),
    ),
    "phone-repair-vat": (
        Listed("Screen replacement", "Zento 8", "Screen replacement,Zento 8,400.00,420.00", "420.00"),
        Listed("Battery replacement", "Zento 8", "Battery replacement,Zento 8,200.00,210.00", "210.00"),
        Listed("Charging port cleaning", "", "Charging port cleaning,,50.00,52.50", "52.50"),
    ),
    "caterer-group-price": (
        Listed("Mixed grill buffet", "per person", "Mixed grill buffet,per person,95,78", "95"),
        Listed("Vegetarian buffet", "per person", "Vegetarian buffet,per person,80,66", "80"),
    ),
    "coffee-gear-euro": (
        Listed("Stovetop moka pot", "6 cups", "Stovetop moka pot,6 cups,39,EUR", "39", "0"),
        Listed("Paper filters", "100 pcs", "Paper filters,100 pcs,18,AED", "18"),
    ),
    "boat-trips-placeholder": (
        Listed("Sunset cruise", "adult", "Sunset cruise,adult,145", "145"),
        Listed("Sunset cruise", "child", "Sunset cruise,child,95", "95"),
    ),
    "arabic-abayas": (
        Listed("عباية كتان", "وسط", "عباية كتان,وسط,٣٢٠ د.إ", "320"),
        Listed("عباية كتان", "كبير", "عباية كتان,كبير,٣٨٠ د.إ", "380"),
        Listed("شيلة قطن", "", "شيلة قطن,,٦٠ د.إ", "60"),
    ),
    "florist-two-not-raised": (
        Listed("Rose bouquet", "12 stems", "Rose bouquet,12 stems,AED 99", "99"),
        Listed("Rose bouquet", "24 stems", "Rose bouquet,24 stems,AED 180", "180"),
        Listed("Rose bouquet", "50 stems", "Rose bouquet,50 stems,AED 340", "340"),
    ),
    "sports-sale-over": (
        Listed("Running vest", "", "Running vest,110,", "110"),
        Listed("Swim goggles", "", "Swim goggles,60,45", "45"),
    ),
    "nail-salon-extra-treatment": (
        Listed("Gel manicure", "", "Gel manicure,120", "120"),
        Listed("Classic pedicure", "", "Classic pedicure,105", "105"),
    ),
    "gym-extra-term": (
        Listed("Membership", "1 month", "Membership,1 month,299", "299"),
        Listed("Membership", "3 months", "Membership,3 months,799", "799"),
        Listed("Day pass", "", "Day pass,,50", "50"),
    ),
    "hardware-other-drill-bit": (
        Listed("Masonry drill bit 8 mm", "", "Masonry drill bit 8 mm,14.00", "14.00"),
    ),
    "laundry-neighbour-price": (
        Listed("Shirt, wash and iron", "", "Shirt, wash and iron;9.00", "9.00"),
        Listed("Shirt, iron only", "", "Shirt, iron only;5.00", "5.00"),
        Listed("Duvet cover, wash and iron", "", "Duvet cover, wash and iron;22.00", "22.00"),
    ),
    "driving-school-timetable-gone": (
        Listed("Beginner course", "20 lessons", "Beginner course,20 lessons,2300", "2300"),
    ),
    "paint-page-down-and-price": (
        Listed("Matt wall paint 1 litre", "", "Matt wall paint 1 litre,,48", "48"),
        Listed("Matt wall paint 4 litres", "", "Matt wall paint 4 litres,,165", "165"),
        Listed("Flat brush", "5 cm", "Flat brush,5 cm,17.50", "17.50"),
    ),
    "spare-parts-several": (
        Listed("Brake pad set, front", "", '20418,"Brake pad set, front",,286.00', "286.00"),
        Listed("Brake disc", "280 mm", "20533,Brake disc,280 mm,215.00", "215.00"),
        Listed("Oil filter", "", "31007,Oil filter,,43.00", "43.00"),
        Listed("Air filter", "", "31012,Air filter,,49.50", "49.50"),
    ),
    "aquarium-orders-to-ai": (
        Listed("Glass tank", "60 litres", "Glass tank,60 litres,385", "385"),
        Listed("Tank heater", "", "Tank heater,,89", "89"),
    ),
    "sound-butcher": (
        Listed("Lamb chops", "1 kg", "Lamb chops,1 kg,78", "78"),
        Listed("Beef mince", "1 kg", "Beef mince,1 kg,46", "46"),
        Listed("Beef mince", "500 g", "Beef mince,500 g,24", "24"),
    ),
    "sound-optician": (
        Listed("Reading glasses", "", "Reading glasses,40,129", "129"),
        Listed("Sunglasses, polarised", "", '"Sunglasses, polarised",6,"1,045.00"', "1045.00"),
        Listed("Lens cloth", "", "Lens cloth,300,7.50", "7.50"),
    ),
    "sound-arabic-perfume": (
        Listed("عطر المسك", "٣٠ مل", "عطر المسك,٣٠ مل,٢٤٥ درهم", "245"),
        Listed("دخون عود", "", "دخون عود,,١٣٠ درهم", "130"),
    ),
    "sound-tailor": (
        Listed("Polo shirt", "age 6", "Polo shirt\tage 6\t42", "42"),
        Listed("Polo shirt", "age 12", "Polo shirt\tage 12\t48", "48"),
        Listed("Trousers", "age 6", "Trousers\tage 6\t65", "65"),
        Listed("Trousers", "age 12", "Trousers\tage 12\t74", "74"),
    ),
    "sound-car-rental": (
        Listed("Small car", "per day", "Small car,per day,110", "110"),
        Listed("Small car", "per week", "Small car,per week,660", "660"),
        Listed("Seven-seater", "per day", "Seven-seater,per day,240", "240"),
    ),
    "sound-cleaners-two-lists": (
        Listed("Deep clean", "2 bedrooms", "Deep clean;2 bedrooms;550", "550"),
        Listed("Window cleaning", "one floor", "Window cleaning;one floor;380", "380"),
    ),
    "sound-barber-from": (
        Listed("Haircut", "", "Haircut,60", "60"),
        Listed("Hot towel shave", "", "Hot towel shave,45", "45"),
    ),
    "sound-lighting-net-vat-total": (
        Listed("Brass pendant light", "", "Brass pendant light,300.00,15.00,315.00", "315.00"),
        Listed("Rattan shade", "", "Rattan shade,160.00,8.00,168.00", "168.00"),
    ),
    "sound-guitar-two-currencies": (
        Listed("Classical guitar", "", "Classical guitar,200,735", "735"),
        Listed("Guitar strap", "", "Guitar strap,15,55", "55"),
    ),
    "sound-luggage-percent-off": (
        Listed("Cabin case", "", "Cabin case,,200,25%", "200", "0.75"),
        Listed("Packing cubes", "set of 4", "Packing cubes,set of 4,64,", "64"),
    ),
    "sound-tea-names": (
        Listed("Loose mint tea", "", '"Mint tea, loose",32', "32"),
        Listed("Ginger & lemon tea", "", "Ginger and lemon tea,36", "36"),
        Listed("Grey tea tin", "", '"Tea tin, gray",28', "28"),
    ),
    "sound-nuts-other-units": (
        Listed("Roasted almonds", "0.5 kg", "Roasted almonds,500 g,44", "44"),
        Listed("Roasted almonds", "1 kg", "Roasted almonds,1000 g,82", "82"),
        Listed("Filled dates", "12 pieces", "Filled dates,1 dozen,39", "39"),
    ),
    "sound-pottery-orders-to-ai": (
        Listed("Evening class", "", "Evening class,,155", "155"),
        Listed("Family morning", "4 people", "Family morning,4 people,390", "390"),
    ),
}
