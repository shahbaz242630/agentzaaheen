// The connections' words. The real ones say "Live"; here every connection is made up, and says that.
export * from "../../../dashboard/src/components/connectHelpers";
import {
  STATUS as REAL_STATUS,
  USE_WORDS as REAL_USE_WORDS,
  cardStatus as realCardStatus,
} from "../../../dashboard/src/components/connectHelpers";

const SET_UP = "Set up (made up)";

export const STATUS: typeof REAL_STATUS = { ...REAL_STATUS, live: { ...REAL_STATUS.live, word: SET_UP } };
export const USE_WORDS: typeof REAL_USE_WORDS = { ...REAL_USE_WORDS, live: { words: SET_UP, tone: "ok" } };

export const cardStatus: typeof realCardStatus = (service, now) => {
  const real = realCardStatus(service, now);
  return real.words === REAL_STATUS.live.word ? { ...real, words: SET_UP } : real;
};
