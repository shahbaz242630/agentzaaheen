"""Every shown price beside the line of the owner's list it was compared with, worked out by hand.

This is the second writing of the answers: a test holds it against the pages, the lists and the faults.
A product that is not here is in none of its website's lists.
"""

from __future__ import annotations

from tests.fixtures.customer_desk_sites_2.listed import Listed

LISTED: dict[str, tuple[Listed, ...]] = {
    "cheese-counter": (
        Listed("Halloumi", "250 g", "CH01;Halloumi;250 g;19.00", "19.00"),
        Listed("Aged gouda", "200 g", "CH02;Aged gouda;200 g;37.00", "37.00"),
        Listed("Goat cheese log", "150 g", "CH03;Goat cheese log;150 g;27.50", "27.50"),
    ),
    "pet-food": (
        Listed("Chicken dog food", "3 kg", "own brand,Chicken dog food,3kg,68 AED", "68"),
        Listed("Chicken dog food", "10 kg", "own brand,Chicken dog food,10kg,195 AED", "195"),
        Listed("Salmon cat food", "2 kg", "own brand,Salmon cat food,2kg,59 AED", "59"),
    ),
    "curtain-maker": (
        Listed("Blackout curtain", "140 x 250 cm", "Blackout curtain,140 x 250 cm,340,357", "357"),
        Listed("Bamboo blind", "100 x 160 cm", "Bamboo blind,100 x 160 cm,220,231", "231"),
    ),
    "party-balloons": (
        Listed("Balloon arch", "", "450,Balloon arch", "450"),
        Listed("Helium balloon", "", "12,Helium balloon", "12"),
        Listed("Birthday banner", "", "25,Birthday banner", "25"),
    ),
    "camera-shop": (
        Listed("Carbon tripod", "", "Carbon tripod,,120,440", "440"),
        Listed("Camera strap", "", "Camera strap,,20,75", "75"),
        Listed("Memory card", "128 GB", "Memory card,128 GB,25,92", "92"),
    ),
    "stationery-trade-price": (
        Listed("Copy paper A4", "500 sheets", "Copy paper A4\t500 sheets\t14.00\t19.00", "19.00"),
        Listed("Fountain pen", "", "Fountain pen\t\t61.00\t85.00", "85.00"),
        Listed("Desk calendar", "", "Desk calendar\t\t20.00\t30.00", "30.00"),
    ),
    "arabic-plants": (
        Listed("شجرة ليمون", "", "شجرة ليمون,195", "195"),
        Listed("نبتة صبار", "", "نبتة صبار,35", "35"),
        Listed("ريحان", "", "ريحان,15", "15"),
    ),
    "silver-jeweller": (
        Listed("Silver bracelet", "", 'J-11,Silver bracelet,silver,"AED 1,475.00"', "1475.00"),
        Listed("Moonstone ring", "", "J-12,Moonstone ring,silver,AED 680.00", "680.00"),
        Listed("Pearl earrings", "", 'J-15,Pearl earrings,pearl,"AED 1,150.00"', "1150.00"),
    ),
    "shoe-repair": (
        Listed("New heels", "", "New heels,45", "45"),
        Listed("New soles", "", "New soles,110", "110"),
        Listed("Leather polish", "", "Leather polish,20", "20"),
        Listed("Zip replacement", "", "Zip replacement,50", "50"),
    ),
    "mattress-sale": (
        Listed("Foam mattress", "single", "Foam mattress;single;1490;890", "890"),
        Listed("Foam mattress", "double", "Foam mattress;double;1990;1290", "1290"),
    ),
    "swim-school": (
        Listed("Parent and baby course", "8 lessons", "Parent and baby course,8 lessons,640", "640"),
        Listed(
            "Beginners' swimming course", "10 lessons", "Beginners' swimming course,10 lessons,850", "850"
        ),
    ),
    "pool-supplies": (
        Listed("Chlorine tablets 1 kg", "", "Chlorine tablets 1 kg,24,55.00", "55.00"),
        Listed("Chlorine tablets 5 kg", "", "Chlorine tablets 5 kg,9,225.00", "225.00"),
        Listed("Leaf net", "", "Leaf net,17,38.00", "38.00"),
    ),
    "board-game-shop": (
        Listed("Travel backgammon", "", "Travel backgammon,98", "98"),
        Listed("Marble chess set", "", "Marble chess set,260", "260"),
        Listed("Playing cards", "", "Playing cards,16", "16"),
    ),
    "tile-shop": (
        Listed("White wall tile", "per square metre", "White wall tile,per square metre,48", "48"),
        Listed("Terrazzo floor tile", "per square metre", "Terrazzo floor tile,per square metre,135", "135"),
    ),
    "ice-cream-tub": (
        Listed("Mango sorbet", "500 ml", "Mango sorbet,500 ml,AED 28", "28"),
        Listed("Mango sorbet", "1 litre", "Mango sorbet,1 litre,AED 49", "49"),
    ),
    "music-school": (
        Listed("Piano lesson", "45 minutes", "Piano lesson;45 minutes;140", "140"),
        Listed("Violin lesson", "45 minutes", "Violin lesson;45 minutes;150", "150"),
    ),
    "photo-studio-competition": (Listed("Passport photos", "set of 8", "Passport photos,set of 8,35", "35"),),
    "physiotherapy": (
        Listed("Physiotherapy session", "30 minutes", "Physiotherapy session,30 min,220", "220"),
        Listed("Physiotherapy session", "60 minutes", "Physiotherapy session,60 min,390", "390"),
        Listed("First assessment", "", "First assessment,,300", "300"),
    ),
    "bookshop-several": (
        Listed("The Lighthouse Cat", "hardback", "The Lighthouse Cat,hardback,4,89.00", "89.00"),
        Listed("The Lighthouse Cat", "paperback", "The Lighthouse Cat,paperback,11,45.00", "45.00"),
        Listed(
            "Desert Birds, a Field Guide",
            "paperback",
            '"Desert Birds, a Field Guide",paperback,3,95.00',
            "95.00",
        ),
        Listed("Brass bookmark", "", "Brass bookmark,,20,30.00", "30.00"),
    ),
    "drone-shop-orders-to-ai": (
        Listed("Beginner drone", "", "Beginner drone,599", "599"),
        Listed("Spare drone battery", "", "Spare drone battery,130", "130"),
    ),
    "sound-sewing": (
        Listed("Printed cotton", "per metre", "Fabric,Printed cotton,per metre,29.00", "29.00"),
        Listed("Merino yarn", "100 g", "Yarn,Merino yarn,100 g,34.50", "34.50"),
        Listed("Sewing scissors", "", "Tools,Sewing scissors,,62.00", "62.00"),
    ),
    "sound-electrician": (
        Listed("Call-out visit", "", "Call-out visit: 120 AED", "120"),
        Listed("Ceiling fan installation", "", "Ceiling fan installation: 180 AED", "180"),
        Listed("Socket replacement", "", "Socket replacement: 65 AED", "65"),
    ),
    "sound-arabic-spices": (
        Listed("كمون مطحون", "250 غرام", "كمون مطحون;250 غرام;18 درهم", "18"),
        Listed("هيل", "100 غرام", "هيل;100 غرام;42 درهم", "42"),
        Listed("بهارات كبسة", "250 غرام", "بهارات كبسة;250 غرام;26 درهم", "26"),
    ),
    "sound-pram-shop": (
        Listed("City pram", "", "PR-100,City pram,grey,1899", "1899"),
        Listed("Infant car seat", "", "PR-210,Infant car seat,black,749", "749"),
        Listed("Rain cover", "", "PR-333,Rain cover,clear,55", "55"),
    ),
    "sound-massage": (
        Listed("Back massage", "30 minutes", "Back massage\t30 minutes\tAED 130", "130"),
        Listed("Back massage", "60 minutes", "Back massage\t60 minutes\tAED 230", "230"),
        Listed("Hot stone massage", "60 minutes", "Hot stone massage\t60 minutes\tAED 290", "290"),
    ),
    "sound-picture-framer": (
        Listed("Walnut frame", "A4", "65,Walnut frame,A4", "65"),
        Listed("Walnut frame", "A3", "90,Walnut frame,A3", "90"),
        Listed("Walnut frame", "A2", "135,Walnut frame,A2", "135"),
    ),
    "sound-kitchenware-vat-added": (
        Listed("Frying pan", "28 cm", "Frying pan,28 cm,140", "140", "1.05"),
        Listed("Stock pot", "6 litres", "Stock pot,6 litres,260", "260", "1.05"),
    ),
    "sound-packaging-wholesale": (
        Listed("Moving box", "large", "Moving box,large,5.00,8.00,11.00", "11.00"),
        Listed("Bubble wrap", "10 metres", "Bubble wrap,10 metres,12.00,18.00,24.00", "24.00"),
    ),
    "sound-handbag-sale": (
        Listed("Leather handbag", "", "Leather handbag,560,420", "420"),
        Listed("Evening clutch", "", "Evening clutch,190,", "190"),
    ),
    "sound-water-delivery-units": (
        Listed("Spring water", "1.5 litres", "Spring water,1.5L,3.00", "3.00"),
        Listed("Spring water", "330 ml", "Spring water,330ml,1.25", "1.25"),
        Listed("Sparkling water", "750 ml", "Sparkling water,750ml,6.00", "6.00"),
    ),
    "sound-toy-names": (
        Listed("Building Blocks", "", "building blocks,95", "95"),
        Listed("Pull-along duck", "", "Pull along duck,48", "48"),
        Listed("Hand puppets", "", "Hand puppet,33", "33"),
    ),
    "sound-telescope-dollar-list": (
        Listed("Travel telescope", "", "Travel telescope,200.00", "200.00", "3.6725"),
        Listed("Star map", "", "Star map,40.00", "40.00", "3.6725"),
    ),
    "sound-escape-room-orders-to-ai": (
        Listed("The Clockmaker's Attic", "2 players", "The Clockmaker's Attic,2 players,240", "240"),
        Listed("The Clockmaker's Attic", "4 players", "The Clockmaker's Attic,4 players,400", "400"),
    ),
}
