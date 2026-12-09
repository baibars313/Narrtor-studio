import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva("inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11.5px] font-semibold whitespace-nowrap [&_svg]:size-3",
  { variants: { variant: {
    default: "bg-primary/15 text-primary",
    secondary: "bg-secondary text-muted-foreground",
    success: "bg-success/15 text-success",
    warning: "bg-warning/15 text-warning",
    destructive: "bg-destructive/15 text-destructive",
    info: "bg-info/15 text-info",
    outline: "border text-muted-foreground",
  } }, defaultVariants: { variant: "default" } });

export const Badge = ({ className, variant, ...p }: React.ComponentProps<"span"> & VariantProps<typeof badgeVariants>) =>
  <span className={cn(badgeVariants({ variant }), className)} {...p} />;
