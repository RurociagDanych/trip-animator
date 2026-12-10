/** Scaled overlay layer wrapper for the stage frame. */
import { type ReactNode } from "react";

export interface FrameLayerProps {
  frame: { width: number; height: number };
  scale: number;
  zClass?: string;
  testId?: string;
  children: ReactNode;
}

export function FrameLayer({ frame, scale, zClass, testId, children }: FrameLayerProps) {
  if (scale === 1) {
    return <>{children}</>;
  }
  return (
    <div
      data-testid={testId}
      className={`pointer-events-none absolute left-0 top-0 ${zClass ?? ""}`}
      style={{
        width: `${frame.width}px`,
        height: `${frame.height}px`,
        transform: `scale(${scale})`,
        transformOrigin: "top left",
      }}
    >
      {children}
    </div>
  );
}
