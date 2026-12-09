import * as React from "react";
import * as T from "@radix-ui/react-tabs";
import { cn } from "@/lib/utils";

export const Tabs = T.Root;
export const TabsList = ({ className, ...p }: React.ComponentProps<typeof T.List>) =>
  <T.List className={cn("inline-flex h-9 items-center rounded-lg bg-secondary p-1 text-muted-foreground", className)} {...p} />;
export const TabsTrigger = ({ className, ...p }: React.ComponentProps<typeof T.Trigger>) =>
  <T.Trigger className={cn("inline-flex h-7 items-center gap-1.5 rounded-md px-3 text-sm font-medium transition-all cursor-pointer data-[state=active]:bg-card data-[state=active]:text-foreground data-[state=active]:shadow-sm [&_svg]:size-3.5", className)} {...p} />;
export const TabsContent = ({ className, ...p }: React.ComponentProps<typeof T.Content>) =>
  <T.Content className={cn("mt-4 outline-none", className)} {...p} />;
