import * as React from "react";
import * as SliderP from "@radix-ui/react-slider";
import * as SwitchP from "@radix-ui/react-switch";
import * as TooltipP from "@radix-ui/react-tooltip";
import * as DM from "@radix-ui/react-dropdown-menu";
import { cn } from "@/lib/utils";

export function Slider({ className, ...p }: React.ComponentProps<typeof SliderP.Root>) {
  return (
    <SliderP.Root className={cn("relative flex w-full touch-none select-none items-center cursor-pointer", className)} {...p}>
      <SliderP.Track className="relative h-1.5 w-full grow overflow-hidden rounded-full bg-secondary">
        <SliderP.Range className="absolute h-full bg-primary" />
      </SliderP.Track>
      <SliderP.Thumb className="block size-3.5 rounded-full border-2 border-primary bg-background shadow transition-transform hover:scale-125 focus-visible:outline-none" />
    </SliderP.Root>
  );
}

export const Switch = ({ className, ...p }: React.ComponentProps<typeof SwitchP.Root>) => (
  <SwitchP.Root className={cn("peer inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border-2 border-transparent transition-colors data-[state=checked]:bg-primary data-[state=unchecked]:bg-input", className)} {...p}>
    <SwitchP.Thumb className="pointer-events-none block size-4 rounded-full bg-background shadow-lg transition-transform data-[state=checked]:translate-x-4 data-[state=unchecked]:translate-x-0" />
  </SwitchP.Root>
);

export const TooltipProvider = TooltipP.Provider;
export function Tip({ content, children }: { content: React.ReactNode; children: React.ReactNode }) {
  return (
    <TooltipP.Root delayDuration={250}>
      <TooltipP.Trigger asChild>{children}</TooltipP.Trigger>
      <TooltipP.Portal>
        <TooltipP.Content sideOffset={6} className="z-50 rounded-md bg-foreground px-2 py-1 text-xs text-background shadow">{content}</TooltipP.Content>
      </TooltipP.Portal>
    </TooltipP.Root>
  );
}

export const DropdownMenu = DM.Root;
export const DropdownMenuTrigger = DM.Trigger;
export const DropdownMenuContent = ({ className, ...p }: React.ComponentProps<typeof DM.Content>) => (
  <DM.Portal><DM.Content sideOffset={4} align="end" className={cn("z-50 min-w-44 rounded-md border bg-popover p-1 shadow-xl", className)} {...p} /></DM.Portal>
);
export const DropdownMenuItem = ({ className, ...p }: React.ComponentProps<typeof DM.Item>) => (
  <DM.Item className={cn("flex cursor-pointer select-none items-center gap-2 rounded-sm px-2 py-1.5 text-sm outline-none data-[highlighted]:bg-accent data-[disabled]:opacity-50 [&_svg]:size-4 [&_svg]:text-muted-foreground", className)} {...p} />
);
export const DropdownMenuSeparator = () => <DM.Separator className="my-1 h-px bg-border" />;

export function Empty({ icon, title, children }: { icon?: React.ReactNode; title: string; children?: React.ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed px-6 py-14 text-center">
      {icon && <div className="text-muted-foreground [&_svg]:size-8">{icon}</div>}
      <div className="font-medium">{title}</div>
      {children && <div className="text-sm text-muted-foreground max-w-md">{children}</div>}
    </div>
  );
}

export function Stat({ label, value, sub, icon }: { label: string; value: React.ReactNode; sub?: React.ReactNode; icon?: React.ReactNode }) {
  return (
    <div className="rounded-xl border bg-card p-4">
      <div className="flex items-center justify-between text-[12.5px] text-muted-foreground">{label}<span className="[&_svg]:size-4">{icon}</span></div>
      <div className="mt-1.5 text-2xl font-semibold tabular">{value}</div>
      {sub && <div className="mt-0.5 text-xs text-muted-foreground">{sub}</div>}
    </div>
  );
}
