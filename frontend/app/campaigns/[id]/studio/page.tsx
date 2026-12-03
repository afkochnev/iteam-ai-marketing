"use client";

import { useParams } from "next/navigation";
import { StudioWorkspace } from "@/components/studio/workspace";
import { WebsiteContentManager } from "@/components/studio/website-content-manager";

export default function StudioPage() {
  const { id } = useParams<{ id: string }>();
  return <><WebsiteContentManager key={"wcm-" + id} campaignId={id} /><StudioWorkspace key={id} campaignId={id} /></>;
}
