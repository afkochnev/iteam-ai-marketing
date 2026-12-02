"use client";
import { Suspense, useEffect } from "react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useAuth } from "@/components/auth-provider";
import { HypothesisLifecyclePanel } from "@/components/hypothesis-lifecycle";

function HypothesesContent() {
  const {id} = useParams<{id: string}>();
  const {user, loading} = useAuth();
  const router = useRouter();
  const search = useSearchParams();
  const sourceAnalysisId = search.get("source_analysis_id") ?? "";
  useEffect(() => {if (!loading && !user) router.replace("/login");}, [loading, user, router]);
  if (loading || !user) return <p role="status">Проверка доступа…</p>;
  return <HypothesisLifecyclePanel key={`${id}:${sourceAnalysisId}`} campaignId={id} sourceAnalysisId={sourceAnalysisId} />;
}
export default function HypothesesPage() {
  return <Suspense fallback={<p role="status">Загрузка гипотез…</p>}><HypothesesContent /></Suspense>;
}
