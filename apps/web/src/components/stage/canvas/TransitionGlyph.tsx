/** Icon glyph for stage transition markers. */
import { BedDouble, Coffee, MapPin, Tent, TrainFront, Utensils } from "lucide-react";
import { type TransitionIcon } from "../../../lib/api/types";

export function TransitionGlyph({ icon }: { icon: TransitionIcon }) {
  switch (icon) {
    case "bed":
      return <BedDouble className="h-3.5 w-3.5" aria-hidden="true" />;
    case "meal":
      return <Utensils className="h-3.5 w-3.5" aria-hidden="true" />;
    case "coffee":
      return <Coffee className="h-3.5 w-3.5" aria-hidden="true" />;
    case "tent":
      return <Tent className="h-3.5 w-3.5" aria-hidden="true" />;
    case "transport":
      return <TrainFront className="h-3.5 w-3.5" aria-hidden="true" />;
    default:
      return <MapPin className="h-3.5 w-3.5" aria-hidden="true" />;
  }
}
