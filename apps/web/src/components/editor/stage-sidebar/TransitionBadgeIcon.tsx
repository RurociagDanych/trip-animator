/** Small icon for a stage end-stop transition badge. */
import {
  BedDouble,
  Coffee,
  Tent,
  TrainFront,
  Utensils,
} from "lucide-react";
import type { TransitionIcon } from "../../../lib/api/types";

export function TransitionBadgeIcon({ icon }: { icon: TransitionIcon }) {
  switch (icon) {
    case "bed":
      return <BedDouble className="h-3 w-3" aria-hidden="true" />;
    case "meal":
      return <Utensils className="h-3 w-3" aria-hidden="true" />;
    case "coffee":
      return <Coffee className="h-3 w-3" aria-hidden="true" />;
    case "tent":
      return <Tent className="h-3 w-3" aria-hidden="true" />;
    case "transport":
      return <TrainFront className="h-3 w-3" aria-hidden="true" />;
    default:
      return null;
  }
}
