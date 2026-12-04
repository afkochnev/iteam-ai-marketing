"use client";

import { useParams } from "next/navigation";
import { StudioWorkspace } from "@/components/studio/workspace";
import { WebsiteContentManager } from "@/components/studio/website-content-manager";
import { WebsiteInventoryPanel } from "@/components/studio/website-inventory";
import { WebsiteMaintenancePanel } from "@/components/studio/website-maintenance";
import { WebsiteAuditPanel } from "@/components/studio/website-audit";

export default function StudioPage() {
  const { id } = useParams<{ id: string }>();
  return <><WebsiteInventoryPanel key={"inventory-" + id} campaignId={id} /><WebsiteMaintenancePanel key={"maintenance-" + id} campaignId={id} /><WebsiteAuditPanel key={"audit-" + id} campaignId={id} /><WebsiteContentManager key={"wcm-" + id} campaignId={id} /><StudioWorkspace key={id} campaignId={id} /></>;
}
