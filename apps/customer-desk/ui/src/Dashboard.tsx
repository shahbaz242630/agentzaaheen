// The real app. It opens anew with the first added business: Home then starts on the businesses side by side.
import { App } from "../../../dashboard/src/App";
import { useSetup } from "./setupState";

export function Dashboard() {
  const several = useSetup()?.samples.some((one) => one.added) === true;
  return <App key={several ? "several" : "one"} />;
}
