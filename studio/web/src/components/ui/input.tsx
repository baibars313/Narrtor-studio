import * as React from "react";
import { cn } from "@/lib/utils";

export const Input = ({ className, ...p }: React.ComponentProps<"input">) => (
  <input className={cn("h-9 w-full min-w-0 rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none transition-[color,box-shadow] placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/40 disabled:opacity-50 file:border-0 file:bg-transparent file:text-sm file:font-medium", className)} {...p} />
);
export const Textarea = ({ className, ...p }: React.ComponentProps<"textarea">) => (
  <textarea className={cn("w-full min-h-20 rounded-md border border-input bg-transparent px-3 py-2 text-sm shadow-xs outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/40 disabled:opacity-50 scrollbar-thin", className)} {...p} />
);
export const Label = ({ className, ...p }: React.ComponentProps<"label">) => (
  <label className={cn("text-[13px] font-medium text-muted-foreground flex flex-col gap-1.5", className)} {...p} />
);
