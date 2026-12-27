import { Clock } from "lucide-react";
import { Outlet } from "react-router-dom";
import { AppSidebar } from "@/components/app-sidebar";
import { Separator } from "@/components/ui/separator";
import { SidebarFooterProvider, useSidebarContext } from "@/context/SidebarContext";
import {
  SidebarInset,
  SidebarProvider as SidebarUIProvider,
  SidebarTrigger,
} from "@/components/ui/sidebar";

function Layout({ children }: { children?: React.ReactNode }) {
  const { sidebarFooter } = useSidebarContext();
  return (
    <div className="bg-background text-foreground flex min-h-screen w-full">
      <AppSidebar sidebarFooter={sidebarFooter} />
      <SidebarInset>
        <header className="sticky top-0 z-30 flex h-12 shrink-0 items-center gap-3 border-b bg-background px-4">
          <SidebarTrigger className="-ml-1" />
          <Separator
            orientation="vertical"
            className="data-[orientation=vertical]:h-4 md:hidden"
          />
          <div className="flex items-center gap-2 md:hidden">
            <div className="bg-sidebar-primary text-sidebar-primary-foreground flex size-6 items-center justify-center rounded-md">
              <Clock className="size-3.5" aria-hidden="true" />
            </div>
            <span className="text-[15px] font-medium tracking-tight">LifeLog</span>
          </div>
        </header>
        <main className="flex-1">
          {children ? children : <Outlet />}
        </main>
      </SidebarInset>
    </div>
  );
}

export default function DashboardLayout({ children }: { children?: React.ReactNode }) {
  return (
    <SidebarFooterProvider>
      <SidebarUIProvider>
        <Layout>{children}</Layout>
      </SidebarUIProvider>
    </SidebarFooterProvider>
  );
}
