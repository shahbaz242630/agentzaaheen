// Windows Hello through the browser's own WebAuthn (ADR-SEC-007, ADR-SEC-010). The server
// makes the options and checks the answers; this file only hands them over.
// It uses the browser's JSON helpers (Chrome and Edge 129+), so no library.
import {
  ApiError,
  api,
  type Decided,
  type Lesson,
  type MarkedAll,
  type NameCheck,
  type PasskeysPage,
  type Published,
  type RegistryPage,
  type RemovedNames,
  type SendResult,
} from "./api";
import { OUTER_SIGN_IN_ENDED } from "./outerSignIn";

export class PasskeyProblem extends Error {
  constructor(readonly reason: "unsupported" | "wrong_address" | "cancelled") {
    super(reason);
  }
}

// What each problem means, in the Chairman's words (Customize and the sign-in screen).
export const PASSKEY_PROBLEM: Record<PasskeyProblem["reason"], string> = {
  unsupported: "This browser can't use passkeys. Use Chrome or Edge (version 129 or newer).",
  wrong_address: "Passkeys only work when the dashboard is opened at localhost or at your https site address.",
  cancelled:
    "Windows Hello was closed before confirming, so nothing changed. If Bitwarden or another password manager opened instead, choose its option to use another device.",
};

// Passkeys need a name, not an IP: the page must be opened at localhost, or at the owner's https site
// address (ADR-042 §8; the dashboard answers no other name). Each passkey works only where it was made.
export function onPasskeyAddress(): boolean {
  const { hostname, protocol } = window.location;
  if (hostname === "localhost") return true;
  return protocol === "https:" && !hostname.startsWith("[") && !/^[0-9.]+$/.test(hostname);
}

// Whether this page is open at the owner's site address rather than this computer's localhost.
export function atSiteAddress(): boolean {
  return window.location.hostname !== "localhost" && onPasskeyAddress();
}

function supported(): boolean {
  return (
    typeof PublicKeyCredential !== "undefined" &&
    typeof PublicKeyCredential.parseCreationOptionsFromJSON === "function" &&
    typeof PublicKeyCredential.parseRequestOptionsFromJSON === "function"
  );
}

function ready(): void {
  if (!onPasskeyAddress()) throw new PasskeyProblem("wrong_address");
  if (!supported()) throw new PasskeyProblem("unsupported");
}

async function windowsHello<T>(ask: () => Promise<T>): Promise<T> {
  try {
    return await ask();
  } catch (failure) {
    // The person closed the Windows Hello box, or it timed out.
    if (failure instanceof DOMException && failure.name === "NotAllowedError") throw new PasskeyProblem("cancelled");
    throw failure;
  }
}

function asJson(credential: Credential | null): unknown {
  if (!(credential instanceof PublicKeyCredential)) throw new PasskeyProblem("cancelled");
  return credential.toJSON();
}

// Which passkey this browser last used or made (its public credential id), so "Your passkeys" can say
// "this device". Only a hint: kept in this browser, never sent anywhere, and never used to check anything.
const THIS_DEVICE = "agentzaaheen.this-passkey";

function remember(json: unknown): unknown {
  const id = typeof json === "object" && json !== null ? (json as { id?: unknown }).id : undefined;
  try {
    if (typeof id === "string") window.localStorage.setItem(THIS_DEVICE, id);
  } catch {
    // Storage may be switched off; the hint is only a nicety.
  }
  return json;
}

export function thisDevicePasskey(): string | null {
  try {
    return window.localStorage.getItem(THIS_DEVICE);
  } catch {
    return null;
  }
}

// Set up the Chairman's passkey on this laptop (once), using the code printed at start.
export async function setUpPasskey(code: string) {
  ready();
  const options = await api.enrolOptions(code);
  const publicKey = PublicKeyCredential.parseCreationOptionsFromJSON(
    options as unknown as PublicKeyCredentialCreationOptionsJSON,
  );
  const credential = await windowsHello(() => navigator.credentials.create({ publicKey }));
  return api.enrol(code, remember(asJson(credential)));
}

// Set up the first passkey on a fresh install (ADR-SEC-015): no code, only while none exists yet.
export async function setUpFirstPasskey() {
  ready();
  const options = await api.firstRunOptions();
  const publicKey = PublicKeyCredential.parseCreationOptionsFromJSON(
    options as unknown as PublicKeyCredentialCreationOptionsJSON,
  );
  const credential = await windowsHello(() => navigator.credentials.create({ publicKey }));
  return api.firstRun(remember(asJson(credential)));
}

// Approve one request: Windows Hello signs a challenge made for that request only.
export async function approveWithPasskey(requestId: string): Promise<RegistryPage> {
  ready();
  const options = await api.approveOptions(requestId);
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(
    options as unknown as PublicKeyCredentialRequestOptionsJSON,
  );
  const credential = await windowsHello(() => navigator.credentials.get({ publicKey }));
  return api.approve(requestId, asJson(credential));
}

// Sign in to the dashboard (ADR-SEC-010): Windows Hello signs a challenge made for signing in only.
export async function signInWithPasskey() {
  ready();
  const options = await api.signInOptions();
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(
    options as unknown as PublicKeyCredentialRequestOptionsJSON,
  );
  const credential = await windowsHello(() => navigator.credentials.get({ publicKey }));
  return api.signIn(remember(asJson(credential)));
}

// A change that may need the Chairman's passkey: try it; if the server says it is riskier
// ("agents.needs_passkey", "workspaces.needs_passkey"), have Windows Hello sign a challenge made for
// exactly this change, then send it again.
export async function withPasskeyIfNeeded<T>(
  attempt: () => Promise<T>,
  options: () => Promise<Record<string, unknown>>,
  signed: (credential: unknown) => Promise<T>,
): Promise<T> {
  try {
    return await attempt();
  } catch (failure) {
    if (!(failure instanceof ApiError) || !failure.code?.endsWith(".needs_passkey")) throw failure;
  }
  ready();
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(
    (await options()) as unknown as PublicKeyCredentialRequestOptionsJSON,
  );
  const credential = await windowsHello(() => navigator.credentials.get({ publicKey }));
  return signed(asJson(credential));
}

// Approve one proposal (F20 3b-2a): Windows Hello signs a challenge made for that proposal only; the server
// then sends its exact arguments once and says how it went.
export async function approveProposalWithPasskey(slug: string, id: string): Promise<Decided> {
  ready();
  const options = await api.proposalOptions(slug, id);
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(
    options as unknown as PublicKeyCredentialRequestOptionsJSON,
  );
  const credential = await windowsHello(() => navigator.credentials.get({ publicKey }));
  return api.approveProposal(slug, id, asJson(credential));
}

// Approve and send one email draft (ADR-SEC-002): the server first says whether it may be sent now (if not,
// why, and nothing is signed); then Windows Hello signs exactly that reply and the server sends it at most once.
export async function sendDraftWithPasskey(slug: string, id: string): Promise<SendResult | { refused: string }> {
  const ask = await api.sendOptions(slug, id);
  if (!ask.ready || ask.options === null) return { refused: ask.says ?? "It cannot be sent right now." };
  ready();
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(
    ask.options as unknown as PublicKeyCredentialRequestOptionsJSON,
  );
  const credential = await windowsHello(() => navigator.credentials.get({ publicKey }));
  return api.sendDraft(slug, id, asJson(credential));
}

// The signed publish left and no answer that says how it ended came back: it may have been published.
export class PublishUnknown extends Error {}

// Publish one accepted result (ADR-SEC-024): the server first says whether exactly the file shown may be published now
// (if not, why, and nothing is signed); then the passkey signs that file and the server opens one pull request.
export async function publishWithPasskey(slug: string, id: string, digest: string): Promise<Published | { refused: string }> {
  const ask = await api.publishOptions(slug, id, digest);
  if (!ask.ready || ask.options === null) return { refused: ask.says ?? "It cannot be published right now." };
  ready();
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(
    ask.options as unknown as PublicKeyCredentialRequestOptionsJSON,
  );
  const credential = await windowsHello(() => navigator.credentials.get({ publicKey }));
  const signed = asJson(credential);
  try {
    return await api.publishResult(slug, id, digest, signed);
  } catch (failure) {
    // Refused before it was tried (4xx, or an outer sign-in in the way): nothing was published. Else: not known.
    const code = failure instanceof ApiError ? failure.status : null;
    const refused = code !== null && code >= 400 && code < 500;
    if (refused || (failure instanceof ApiError && failure.code === OUTER_SIGN_IN_ENDED)) throw failure;
    throw new PublishUnknown();
  }
}

// Close one publication GitHub can no longer tell about, after looking there: the passkey signs exactly that one.
export async function closePublicationWithPasskey(slug: string, id: string): Promise<Published | { refused: string }> {
  const ask = await api.closePublicationOptions(slug, id);
  if (!ask.ready || ask.options === null) return { refused: ask.says ?? "It cannot be closed right now." };
  ready();
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(
    ask.options as unknown as PublicKeyCredentialRequestOptionsJSON,
  );
  const credential = await windowsHello(() => navigator.credentials.get({ publicKey }));
  return api.closePublication(slug, id, asJson(credential));
}

// The owner confirms there are no customer names (8 Dec 2026): the server first says whether they may (the owner,
// while the list is empty); then the owner's own passkey signs exactly that, for the name key in use.
export async function confirmNoNamesWithPasskey(): Promise<NameCheck> {
  ready();
  const options = await api.confirmNoNamesOptions();
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(
    options as unknown as PublicKeyCredentialRequestOptionsJSON,
  );
  const credential = await windowsHello(() => navigator.credentials.get({ publicKey }));
  return api.confirmNoNames(asJson(credential));
}

// Mark all as Not important (19 Dec): the server first says whether this person may (an owner or admin, nothing later
// than the list's moment); then their own passkey signs exactly this project, mark and moment, and the server marks.
export async function markAllWithPasskey(slug: string, before: string): Promise<MarkedAll> {
  ready();
  const options = await api.markAllOptions(slug, before);
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(
    options as unknown as PublicKeyCredentialRequestOptionsJSON,
  );
  const credential = await windowsHello(() => navigator.credentials.get({ publicKey }));
  return api.markAll(slug, before, asJson(credential));
}

// Accept a lesson in the Board reviewer's words (ADR-050 slice 2): only the owner, with their passkey. The server first
// says whether they may (403 `lesson.owner_passkey` for anyone else); then Windows Hello signs exactly this lesson and
// these words (null keeps the sentence), and the server accepts it.
export async function acceptLessonWithPasskey(slug: string, id: string, text: string | null): Promise<Lesson> {
  ready();
  const options = await api.acceptLessonOptions(slug, id, text);
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(
    options as unknown as PublicKeyCredentialRequestOptionsJSON,
  );
  const credential = await windowsHello(() => navigator.credentials.get({ publicKey }));
  return api.acceptLesson(slug, id, text, asJson(credential));
}

// The owner takes names that are not customers off every project's list (15 Dec 2026): the server first says
// whether they may (the owner, the check on, the names sound); then their own passkey signs exactly those names
// (or, with null, the names automated and own-team mail gave).
export async function removeNamesWithPasskey(names: string | null): Promise<RemovedNames> {
  ready();
  const options = names === null ? await api.removeSendersOptions() : await api.removeNamesOptions(names);
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(
    options as unknown as PublicKeyCredentialRequestOptionsJSON,
  );
  const credential = asJson(await windowsHello(() => navigator.credentials.get({ publicKey })));
  return names === null ? api.removeSenders(credential) : api.removeNames(names, credential);
}

// Add a passkey on this device (ADR-042): Windows Hello first signs with one of your existing passkeys
// (on this device or another), then makes the new one here, kept under `name`.
export async function addPasskeyHere(name: string): Promise<PasskeysPage> {
  ready();
  const stepUp = PublicKeyCredential.parseRequestOptionsFromJSON(
    (await api.addPasskeyStepUp()) as unknown as PublicKeyCredentialRequestOptionsJSON,
  );
  const signed = asJson(await windowsHello(() => navigator.credentials.get({ publicKey: stepUp })));
  const publicKey = PublicKeyCredential.parseCreationOptionsFromJSON(
    (await api.addPasskeyOptions(signed)) as unknown as PublicKeyCredentialCreationOptionsJSON,
  );
  const made = asJson(await windowsHello(() => navigator.credentials.create({ publicKey })));
  const page = await api.addPasskey(name, made);
  remember(made);
  return page;
}

// Remove one of your passkeys: Windows Hello signs with a *different* passkey of yours (never the one removed).
export function removePasskey(ref: string): Promise<PasskeysPage> {
  return withPasskeyIfNeeded(
    () => api.removePasskey(ref),
    () => api.removePasskeyOptions(ref),
    (credential) => api.removePasskey(ref, credential),
  );
}

// Join with an invite's link (ADR-042 slice 4): the server checks the invite, then Windows Hello makes a new
// passkey on this device for the new person; the person, their role and the passkey are saved together.
export async function joinWithInvite(token: string, name: string): Promise<{ signed_in: boolean }> {
  ready();
  const publicKey = PublicKeyCredential.parseCreationOptionsFromJSON(
    (await api.acceptOptions(token, name)) as unknown as PublicKeyCredentialCreationOptionsJSON,
  );
  const made = asJson(await windowsHello(() => navigator.credentials.create({ publicKey })));
  const done = await api.accept(token, made);
  remember(made);
  return done;
}
