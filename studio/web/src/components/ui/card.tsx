import * as React from "react";
import { cn } from "@/lib/utils";

export const Card = ({ className, ...p }: React.ComponentProps<"div">) =>
  <div className={cn("bg-card text-card-foreground rounded-xl border shadow-xs", className)} {...p} />;
export const CardHeader = ({ className, ...p }: React.ComponentProps<"div">) =>
  <div className={cn("flex flex-col gap-1 px-5 pt-5", className)} {...p} />;
export const CardTitle = ({ className, ...p }: React.ComponentProps<"div">) =>
  <div className={cn("font-semibold leading-none tracking-tight", className)} {...p} />;
export const CardDescription = ({ className, ...p }: React.ComponentProps<"div">) =>
  <div className={cn("text-muted-foreground text-sm", className)} {...p} />;
export const CardContent = ({ className, ...p }: React.ComponentProps<"div">) =>
  <div className={cn("px-5 py-5", className)} {...p} />;
