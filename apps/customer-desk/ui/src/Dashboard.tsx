// The real app. It reads its list of projects when it opens, so it opens anew once the other three businesses are there.
import { App } from "../../../dashboard/src/App";
import { useSetup } from "./setupState";

export function Dashboard() {
  return <App key={useSetup()?.others === true ? "four" : "one"} />;
}
