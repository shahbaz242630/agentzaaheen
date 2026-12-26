// What the window on the welcome page plays: one short scene for each area. All of it is made up.
import { Activity, ChartColumn, Check, CodeXml, CreditCard, FileText, Globe, Lightbulb, type LucideIcon, Mail, PenLine, UserRound, X } from "lucide-react";
import type { CSSProperties, ReactNode } from "react";

export interface Scene {
  tab: string;
  icon: LucideIcon;
  about: string;
  from: { icon: LucideIcon; who: string; note: string; shows: (said: boolean) => ReactNode }; // what comes in
  agent: { who: string; says: string };
  board: string; // what the Board checked
  end: string;
  ask?: { button: string; done: string }; // only where a person decides
}

// The place in a row of things that come one after the other.
const nth = (n: number, more: CSSProperties = {}) => ({ ...more, "--n": n }) as CSSProperties;

function List({ lines }: { lines: readonly { text: string; bad?: boolean }[] }) {
  return (
    <ul className="w-list">
      {lines.map(({ text, bad = false }, n) => (
        <li key={text} style={nth(n)} data-bad={bad}>
          {bad ? <X aria-hidden="true" /> : <Check aria-hidden="true" />}
          {text}
        </li>
      ))}
    </ul>
  );
}

function Lamp({ said }: { said: boolean }) {
  return (
    <div className="w-item" data-said={said}>
      <svg viewBox="0 0 48 48" aria-hidden="true">
        <path d="M17 9h14l6 14H11z" fill="#d9a441" />
        <path d="M22.5 23h3v13h-3z" fill="#8c6a24" />
        <rect x="16" y="36" width="16" height="3" rx="1.5" fill="#8c6a24" />
      </svg>
      <span>Brass table lamp</span>
      <span className="w-cost">
        <b aria-hidden={said}>102 dirhams</b>
        <b aria-hidden={!said}>120 dirhams</b>
      </span>
    </div>
  );
}

const Hour = () => (
  <div className="w-bars" role="img" aria-label="The page answered all hour, but for a few minutes">
    {Array.from({ length: 40 }, (_, n) => (
      <i key={n} style={nth(n)} data-bad={n > 29 && n < 33} />
    ))}
  </div>
);

const SALES = [["Mon", 44], ["Tue", 58], ["Wed", 51], ["Thu", 70], ["Fri", 63], ["Sat", 96]] as const;
const VISITS = [["1 Dec", 48], ["8 Dec", 55], ["15 Dec", 68], ["22 Dec", 94]] as const;
const Bars = ({ of, told }: { of: readonly (readonly [string, number])[]; told: string }) => (
  <ul className="w-week" aria-label={told}>
    {of.map(([day, height], n) => (
      <li key={day}>
        <span>
          <i style={nth(n, { height: `${String(height)}%` })} />
        </span>
        {day}
      </li>
    ))}
  </ul>
);

const YES = "Waiting for your yes";

export const SCENES: readonly Scene[] = [
  {
    tab: "Emails", icon: Mail, about: "New email",
    from: { icon: UserRound, who: "Omar", note: "customer", shows: () => <p>I picked the wrong size for my cushion cover. Can you still change it to large?</p> },
    agent: { who: "Customer Support", says: "Hi Omar, no problem. Your order has not been sent yet, so I will change it from small to large." },
    board: "The order can still be changed, and the reply says so.",
    end: YES, ask: { button: "Send reply", done: "Sent to Omar" },
  },
  {
    tab: "Website", icon: Globe, about: "Shop page",
    from: { icon: Globe, who: "Lamps and burners", note: "your website", shows: (said) => <Lamp said={said} /> },
    agent: { who: "Website Monitor", says: "Your price list says 120 dirhams. The website still shows the old price." },
    board: "The new price matches line 5 of your price list.",
    end: YES, ask: { button: "Change price", done: "The price is right again" },
  },
  {
    tab: "Marketing", icon: PenLine, about: "News page",
    from: { icon: Globe, who: "News", note: "your website", shows: () => <p>Nothing new for three months. Customers do not know that gift wrap is free.</p> },
    agent: { who: "Content Writer", says: "Choosing a present? Gift wrap and a handwritten card are free. Just ask when you order." },
    board: "Every fact comes from your own shop rules.",
    end: YES, ask: { button: "Publish post", done: "It is on your news page" },
  },
  {
    tab: "Monitoring", icon: Activity, about: "Last hour",
    from: { icon: Activity, who: "Shop page", note: "checked again and again", shows: Hour },
    agent: { who: "Uptime and Maintenance", says: "The page stopped answering at 14:10 because the server was full. It is back since 14:14." },
    board: "The times match the server records.",
    end: "You got a message at 14:11. Nothing to approve.",
  },
  {
    tab: "Code", icon: CodeXml, about: "New version of your app",
    from: {
      icon: CodeXml, who: "Checks", note: "version 2.4",
      shows: () => <List lines={[{ text: "Code reads well" }, { text: "No known security hole" }, { text: "Test failed: checkout", bad: true }]} />,
    },
    agent: { who: "Code Reviewer", says: "The delivery cost is missing for orders under 200 dirhams. The mistake is in the checkout file." },
    board: "This change explains why the test failed.",
    end: "Your developer knows where to look. Nothing to approve.",
  },
  {
    tab: "Analytics", icon: ChartColumn, about: "This month",
    from: { icon: ChartColumn, who: "Visitors", note: "by week", shows: () => <Bars of={VISITS} told="Visitors by week, more each time" /> },
    agent: { who: "Analytics", says: "More people visit every week, but one in three leaves on the delivery page." },
    board: "The numbers match your website's own statistics.",
    end: "It is in your daily report. Nothing to approve.",
  },
  {
    tab: "Payments", icon: CreditCard, about: "This week",
    from: { icon: CreditCard, who: "Sales", note: "Monday to Saturday", shows: () => <Bars of={SALES} told="Sales by day, Saturday the highest" /> },
    agent: { who: "Revenue Tracker", says: "Saturday was your best day. Three subscriptions did not renew because the cards had expired." },
    board: "The numbers match your payment service.",
    end: "It is in your daily report. Nothing to approve.",
  },
  {
    tab: "Report", icon: FileText, about: "Your day",
    from: {
      icon: FileText, who: "Today", note: "from all your agents",
      shows: () => <List lines={[{ text: "10 emails read, 6 replies ready" }, { text: "1 wrong price found on the website" }, { text: "A supplier asks you to pay into a new account", bad: true }]} />,
    },
    agent: { who: "Head of Operations", says: "Start with the supplier. Call them on a number you already have before you pay." },
    board: "Anything serious comes to you at once.",
    end: "Ready every morning. Nothing to approve.",
  },
  {
    tab: "Learning", icon: Lightbulb, about: "From your corrections",
    from: {
      icon: UserRound, who: "You", note: "shortened two replies",
      shows: () => <p>Your lamp can come back within 14 days. <s>We would also like to thank you for your patience and your interest.</s></p>,
    },
    agent: { who: "Customer Support", says: "You like short replies. Shall I always write them that way?" },
    board: "A lesson counts only after you accept it.",
    end: YES, ask: { button: "Remember this", done: "The next reply is short" },
  },
];
