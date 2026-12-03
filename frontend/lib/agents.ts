export const AGENT_NAMES: Record<string, string> = {
  marketing_analyst: "Маркетинговый аналитик",
  marketing_director: "AI-директор по маркетингу",
  knowledge_keeper: "Хранитель знаний",
  writer: "Писатель",
  smm_manager: "SMM-менеджер",
  website_content_manager: "Менеджер контента сайта",
};

export function agentDisplayName(slug: string, fallback: string): string {
  return AGENT_NAMES[slug] ?? fallback;
}
