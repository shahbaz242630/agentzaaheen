// The dashboard says "Windows Hello" for the owner's passkey. Judges have none, and here a click is the yes, so
// these rules say it that way in every file of the page. They run after the patches of build.mjs. There is no
// rule for "anything else" on purpose: the built page is searched, and the build stops at words no rule covers.
// A space in a pattern also stands for a line break in the source.
const BUTTONS = "Approve|Save and turn on|Save schedule|Save|Remove|Give|Mark private|Connect|Allow email drafts|Join";
const RULES = [
  ["This browser can't use Windows Hello here\\. Use Edge or Chrome\\.", "This browser cannot ask for your yes. Use Edge or Chrome."],
  ["Open the dashboard at http://localhost to use Windows Hello\\.", "The page cannot ask for your yes at this address."],
  [" If Bitwarden or another password manager opened instead, choose its option to use another device\\.", ""],
  ["Windows Hello was closed(?: before confirming)?", "You did not say yes"],
  ["Windows Hello did not confirm(?: it| this exact change| the new passkey)?", "Your yes was not given"],
  [`(${BUTTONS}) with Windows Hello`, "$1"],
  ["one Windows Hello touch", "one yes"],
  ["your passkey \\(Windows Hello asks each time\\)", "your yes, each time"],
  ["\\(Windows Hello\\)", "(asks for your yes)"],
  ["(asks|ask|asking) (?:for )?Windows Hello", "$1 for your yes"],
  ["(needs|Needs) Windows Hello", "$1 your yes"],
  ["(?<=[;,] )Windows Hello confirms", "your yes confirms"],
  ["Windows Hello confirms", "Your yes confirms"],
  ["Windows Hello asks you to confirm", "You are asked for your yes"],
  ["Windows Hello asks twice", "You are asked twice"],
  ["Waiting for Windows Hello", "Waiting for your yes"],
  ["with Windows Hello", "with your yes"],
  // About passkeys themselves (Customize, Access): what one is, without the brand.
  ["Windows Hello, Touch ID or a phone", "a laptop, a tablet or a phone"],
  ["another device or Windows Hello on another computer", "on another device"],
  ["Windows Hello on this computer", "Passkey on this computer"],
  ["master key or Windows Hello is not set up", "master key or your passkey is not set up"],
  ["(?:choose Set up|Set one up with Set up) Windows Hello on the sign-in page", "it is made on the sign-in page"],
  ["Windows Hello can only be set up", "A passkey can only be set up"],
  // The same yes, where the page calls it a passkey.
  ["after your passkey", "after your yes"],
  ["approve it with your passkey", "say yes to it"],
  ["Approve (\\$\\{title\\([^`]*?\\)\\}) with your passkey", "Approve $1"],
  ["(Save and accept|Accept) with passkey", "$1"],
  ["owner and passkey to accept", "it needs the owner's yes"],
  ["asks for the owner's passkey", "asks for your yes"],
  [", with their (?:own )?passkey", ", with your yes"],
  ["Your passkey did not confirm it", "Your yes was not given"],
  ["Confirm with your passkey", "Say yes"],
  ["The passkey check did not pass", "Your yes was not given"],
  ["needs the database and your passkey", "needs your yes"],
].map(([from, to]) => [new RegExp(from.replaceAll(/ (?!\))/g, "\\s+"), "g"), to]);

export function sayYes(code) {
  return RULES.reduce((text, [from, to]) => text.replaceAll(from, to), code);
}

// The one place that may name it: the dialog, about a customer's own install (src/passkeyStandIn.tsx).
export const NOT_SAID = /(?<!with a passkey, such as )Windows\s+Hello/;
