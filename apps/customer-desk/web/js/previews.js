// Preview screens for the parts that are not built yet. Fixed example content and one template: nothing
// here calls the server, runs, measures, or claims to have done anything. To replace a preview with the
// real thing, delete its entry below and add the page.
import { h, icon } from "./dom.js";
import { button, tag } from "./parts.js";

// status: "being_built" (we are working on it) or "planned" (nobody has started).
// A block is [heading, text] or [heading, [lines]] or [heading, { now, after }].
export const PREVIEWS = [
  {
    id: "uptime",
    icon: "pulse",
    status: "being_built",
    name: "Uptime and maintenance",
    line: "Would notice when a site or service stops, and say what to do",
    list: "What it would watch",
    items: [
      {
        title: "Website, home page",
        meta: "Example: not answering",
        blocks: [
          ["What you would see", "The home page of desert-rose.example.com does not answer. The other pages do."],
          ["What it would look at", ["The last change made to the website", "Whether the hosting company reports a problem", "Whether the address itself still works"]],
          ["What it would suggest", "Put back the version from before the last change. That change touched the home page only."],
          ["Your part", "Nothing would be put back without your yes."],
        ],
      },
      {
        title: "Security certificate",
        meta: "Example: ends soon",
        blocks: [
          ["What you would see", "The certificate of the website ends in a few days. After that, browsers warn visitors away."],
          ["What it would suggest", "Renew it now. Here are the steps for your hosting company, in plain words."],
          ["Your part", "Say yes to the renewal, or do it yourself with the steps."],
        ],
      },
      {
        title: "Payment page",
        meta: "Example: slow",
        blocks: [
          ["What you would see", "The payment page answers, but slower than usual."],
          ["What it would look at", ["Whether all pages are slow, or only this one", "The size of the pictures on the page"]],
          ["What it would suggest", "Keep watching, and wake you only if customers can no longer pay."],
        ],
      },
      { title: "Nightly copy of the data", meta: "Example: missing", blocks: [["What you would see", "No fresh copy of the order book was found this morning."], ["What it would suggest", "Make a copy now, then find out why the usual one did not run."], ["Your part", "Choose where copies are kept. They stay on your own server."]] },
    ],
  },
  {
    id: "code",
    icon: "code",
    status: "being_built",
    name: "Code",
    line: "Would review changes to your app and explain failed builds",
    list: "Changes to read",
    items: [
      {
        title: "Show the delivery day in the basket",
        meta: "Example: one remark",
        blocks: [
          ["What the change does", "Customers would see the delivery day before they pay, not after."],
          ["What the review would say", "The day is worked out with the clock of the visitor's computer. A visitor abroad could see the wrong day. Use the shop's own time."],
          ["Suggested change", { now: "day = today(visitor) + 2", after: "day = today(shop) + 2" }],
          ["Your part", "Read the remark. Only you, or your developer, would accept the change."],
        ],
      },
      {
        title: "Failed build: gift boxes page",
        meta: "Example: explained",
        blocks: [
          ["What you would see", "The new version was not put online, because one test failed."],
          ["In plain words", "The page asks for a picture that was renamed last week."],
          ["What it would suggest", "Use the picture's new name. It is a change of one line."],
          ["Later", "Writing the fix itself comes after reviewing. It would wait for your yes too."],
        ],
      },
      { title: "Update of a payment library", meta: "Example: ready to accept", blocks: [["What the change does", "It brings a newer version of the part that talks to the payment company."], ["What the review would say", "No remarks. The tests cover paying, refunds and a refused card."], ["Your part", "Accept it when it suits you."]] },
    ],
  },
  {
    id: "tenders",
    icon: "file",
    status: "planned",
    name: "Tenders and quotations",
    line: "Would read a request at night and have an offer ready by morning",
    list: "Requests",
    items: [
      {
        title: "Hotel group: 200 ceramic bowls",
        meta: "Example: offer drafted",
        blocks: [
          ["What they ask", ["200 ceramic bowls, size large", "Delivered to one address in the city", "An answer before 04:00"]],
          ["What the offer would hold", ["The price for 200 pieces, from your own price list", "The delivery time your rules allow", "How long the offer is valid"]],
          ["What it would ask you", "The price list stops at 100 pieces. Which price do you want for 200?"],
          ["Your part", "Read the offer, change what you like, then say yes."],
        ],
      },
      { title: "School: lamps for a reading room", meta: "Example: questions first", blocks: [["What they ask", "Lamps for a reading room. The number of lamps is missing."], ["What it would suggest", "Ask them how many, and by when, before writing an offer."]] },
      { title: "Export request: gift boxes", meta: "Example: not a fit", blocks: [["What they ask", "Gift boxes of dates, delivered abroad."], ["What it would say", "Your rules say: no delivery abroad. It would write a friendly no, and wait for your yes."]] },
    ],
  },
  {
    id: "live_pricing",
    icon: "tag",
    status: "planned",
    name: "Live pricing",
    line: "Would keep the prices on your website in step with your costs",
    list: "Price changes to decide",
    items: [
      {
        title: "Brass table lamp",
        meta: "Example: cost went up",
        blocks: [
          ["Why", "The supplier's new list has a higher cost for brass."],
          ["What it would suggest", { now: "180 dirhams", after: "195 dirhams" }],
          ["Rule it would follow", "Never below cost, and never more than one change a week for the same item. You set the rules."],
          ["Your part", "Say yes, choose another price, or leave it as it is."],
        ],
      },
      { title: "Linen throw", meta: "Example: leave it", blocks: [["Why", "The cost moved by less than your limit."], ["What it would suggest", "No change."]] },
      { title: "Candle set", meta: "Example: end of season", blocks: [["Why", "Many are left, and the season ends."], ["What it would suggest", { now: "60 dirhams", after: "48 dirhams, until they are gone" }], ["Your part", "Discounts are always your decision."]] },
    ],
  },
  {
    id: "social",
    icon: "megaphone",
    status: "planned",
    name: "Social media and ads",
    line: "Would plan posts and ads, and spend nothing without your yes",
    list: "Plan for a week",
    items: [
      {
        title: "Monday: how a clay burner is made",
        meta: "Example: post",
        blocks: [
          ["The words", "Every clay burner in our shop is shaped by hand, so no two are the same. Which one is yours?"],
          ["Picture it would ask for", "A close photo of the potter's hands. It would use your own pictures only."],
          ["Your part", "Change the words, choose the picture, then say yes."],
        ],
      },
      { title: "Wednesday: gift boxes before the holiday", meta: "Example: ad", blocks: [["Who would see it", "People in the city who look for gifts."], ["The most it could spend", "An amount you set. It would stop there by itself."], ["Your part", "No ad starts, and no money is spent, without your yes."]] },
      { title: "Friday: a question from a customer", meta: "Example: answer", blocks: [["The question", "Can I collect my order on Saturday?"], ["The answer it would write", "Yes, we are open on Saturday from 9:00 to 18:00."], ["Where the fact comes from", "Your opening hours."]] },
    ],
  },
  {
    id: "product_planning",
    icon: "map",
    status: "planned",
    name: "Product planning",
    line: "Would turn what customers ask for into a short plan",
    list: "Ideas from your customers",
    items: [
      {
        title: "Gift wrap you can choose online",
        meta: "Example: worth doing first",
        blocks: [
          ["Why it would come up", "Customers write to ask for gift wrap, although it is free. They cannot see it when they order."],
          ["A small first step", "One line and one box to tick on the order page."],
          ["How you would know it works", "Fewer emails that ask about gift wrap."],
          ["Your part", "Put it in the plan, or not now."],
        ],
      },
      { title: "A size guide for throws and cushions", meta: "Example: next", blocks: [["Why it would come up", "Customers change sizes after they order."], ["A small first step", "One table with sizes in centimetres on each page."]] },
      { title: "Delivery on Sunday", meta: "Example: ask first", blocks: [["Why it would come up", "Some customers are only at home at the weekend."], ["What it would say", "This changes your costs. Ask ten customers before you decide."]] },
    ],
  },
];

// The label comes from the server's own table when it sends one; the entry's status is the fallback.
const known = (s, one) => s.platform?.areas?.find((item) => item.id === one.id);
const statusOf = (s, one) => known(s, one)?.label ?? one.status;

export const previewList = (s) =>
  h(
    "ul.panel.rows",
    null,
    PREVIEWS.map((one) => h("li", { key: `more-${one.id}` }, h("span", null, button("link", "preview", one.name, { id: one.id }), h("small.muted", null, one.line)), tag(statusOf(s, one)))),
  );

const block = ([heading, body]) =>
  h(
    "section",
    null,
    h("h4", null, heading),
    Array.isArray(body)
      ? h("ul.reasons", null, body.map((line) => h("li", null, line)))
      : typeof body === "string"
        ? h("p", null, body)
        : h("dl.swap", null, h("div.before", null, h("dt", null, "Now"), h("dd", null, body.now)), h("div.after", null, h("dt", null, "Suggested"), h("dd", null, body.after))),
  );

export function previewPage(s) {
  const one = PREVIEWS.find((preview) => preview.id === s.preview) ?? PREVIEWS[0];
  const chosen = one.items[s.previewItem] ?? one.items[0];
  return h(
    "div.plain-page.preview",
    { key: `preview-${one.id}` },
    h("p.preview-line", { role: "note" }, icon("info"), "Preview. This part is not built yet; the content is an example."),
    h("header.preview-head", null, h("div", null, h("h1", { domId: "preview-title", tabindex: "-1" }, one.name), h("p", null, `${one.line}.`)), tag(statusOf(s, one))),
    h(
      "div.split",
      null,
      h(
        "section.panel.list",
        { "aria-label": one.list },
        h("div.panel-head", null, h("h2", null, one.list)),
        h(
          "ul.emails",
          null,
          one.items.map((item, i) =>
            h("li", null, h("button.email", { type: "button", act: "preview-item", id: String(i), "aria-current": item === chosen ? "true" : null }, h("span.who", null, item.title), h("span.subject", null, item.meta))),
          ),
        ),
      ),
      h("article.panel.sample-sheet", { key: `item-${one.items.indexOf(chosen)}`, "aria-live": "polite" }, h("h3", null, chosen.title), chosen.blocks.map(block)),
    ),
    h("nav.others", { "aria-label": "Other previews" }, button("ghost", "tab", "Back to tonight's work", { id: "home" }, "back"), PREVIEWS.filter((other) => other !== one).map((other) => button("small", "preview", other.name, { id: other.id }))),
  );
}
