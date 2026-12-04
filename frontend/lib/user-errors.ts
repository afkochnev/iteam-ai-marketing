import { ApiError } from "@/lib/api";

export interface UserErrorPresentation {
  title: string;
  reason: string;
  nextStep: string;
  retryable: boolean;
  signInRequired?: boolean;
  code?: string;
  technicalMessage?: string;
}

const WORDPRESS_RESULT_ERRORS: Record<string, Omit<UserErrorPresentation, "code" | "technicalMessage">> = {
  WORDPRESS_METADATA_UNSUPPORTED: {
    title: "Поля сайта не поддерживаются", reason: "WordPress не подтвердил поддержку нужных SEO-полей. Запись не разрешена.",
    nextStep: "Проверьте поддержку полей и обновите каталог сайта перед новой подготовкой.", retryable: false,
  },
  WORDPRESS_METADATA_MISMATCH: {
    title: "Сохранённые поля не совпали", reason: "Сохранённые SEO-поля, анонс или рубрики WordPress отличаются от согласованной версии.",
    nextStep: "Проверьте сохранённую страницу и сведения операции; результат нельзя считать подтверждённым.", retryable: false,
  },
  WORDPRESS_PUBLIC_PAGE_MISMATCH: {
    title: "Опубликованная страница не совпала", reason: "Публичная страница не подтвердила согласованные SEO, текст, ссылки или изображения.",
    nextStep: "Проверьте страницу и тему WordPress; результат публикации требует сверки.", retryable: false,
  },
};

export function wordpressResultFailure(code: string | null | undefined): string | null {
  return code ? WORDPRESS_RESULT_ERRORS[code]?.reason ?? null : null;
}

const ERROR_HELP: Record<string, Omit<UserErrorPresentation, "code" | "technicalMessage">> = {
  ...WORDPRESS_RESULT_ERRORS,
  FEEDBACK_ANALYSIS_REPAIR_EXHAUSTED: {
    title: "Анализ не прошёл проверку",
    reason: "Ответ модели дважды не соответствовал допустимой структуре или зафиксированным evidence.",
    nextStep: "Не повторяйте анализ многократно. Проверьте техническую категорию ошибки; после устранения причины можно повторить анализ с тем же evidence.",
    retryable: false,
  },
  OPTIMIZATION_EXPERIMENT_SPEC_MISSING: {
    title: "Параметры эксперимента отсутствуют",
    reason: "Для этой старой рекомендации отсутствуют структурированные параметры эксперимента.",
    nextStep: "Сформируйте новый анализ на актуальных данных.", retryable: false,
  },
  EXPERIMENT_CONFIG_REQUIRED: {
    title: "Эксперимент не настроен", reason: "Периоды и группы публикаций ещё не выбраны.",
    nextStep: "Выберите даты и существующие публикации обеих групп.", retryable: false,
  },
  EXPERIMENT_PUBLICATIONS_INVALID: {
    title: "Группы публикаций недоступны", reason: "Публикации должны принадлежать этой кампании.",
    nextStep: "Проверьте публикации обеих групп.", retryable: false,
  },
  EXPERIMENT_SOURCE_CHANGED: {
    title: "Источник изменился", reason: "Точная версия публикации изменилась.",
    nextStep: "Получите новую рекомендацию на актуальных данных.", retryable: false,
  },
  EXPERIMENT_CANCELLED: {
    title: "Эксперимент отменён", reason: "Отменённый эксперимент нельзя запустить.",
    nextStep: "История остаётся доступна для просмотра.", retryable: false,
  },
  EXPERIMENT_ALREADY_COMPLETED: {
    title: "Эксперимент завершён", reason: "Завершённый эксперимент нельзя отменить.",
    nextStep: "Откройте результат и ограничения.", retryable: false,
  },
  OPTIMIZATION_CONTEXT_STALE: {
    title: "Контекст рекомендации устарел",
    reason: "После анализа изменилась версия стратегии кампании.",
    nextStep: "Обновите страницу и получите рекомендации для текущей стратегии.",
    retryable: false,
  },
  OPTIMIZATION_TARGET_STALE: {
    title: "Исходный материал изменился",
    reason: "Версия контента или утверждённый медиаплан больше не актуальны.",
    nextStep: "Проверьте текущую версию и получите новую рекомендацию перед применением.",
    retryable: false,
  },
  OPTIMIZATION_ACTION_NOT_APPROVED: {
    title: "Рекомендация ещё не принята",
    reason: "Применение доступно только после отдельного человеческого решения.",
    nextStep: "Сначала рассмотрите и примите рекомендацию.",
    retryable: false,
  },
  APPROVED_ARTICLES_NOT_FOUND: {
    title: "Не удалось создать медиаплан",
    reason: "В кампании пока нет утверждённых статей.",
    nextStep: "Откройте материалы кампании и утвердите хотя бы одну статью.",
    retryable: false,
  },
  PLAN_ENQUEUE_FAILED: {
    title: "Медиаплан не поставлен в работу",
    reason: "Очередь не приняла задачу на генерацию.",
    nextStep: "Проверьте доступность runtime и повторите действие позже.",
    retryable: true,
  },
  PUBLICATION_PLAN_SOURCE_INVALID: {
    title: "Пост не создан",
    reason: "В медиаплане выбрана версия статьи, которая не совпадает с утверждённой.",
    nextStep: "Проверьте источник пункта медиаплана и его утверждённую версию.",
    retryable: false,
  },
  PUBLICATION_PLAN_NOT_APPROVED: {
    title: "Пост пока нельзя создать",
    reason: "Медиаплан ещё не утверждён или относится к другой кампании.",
    nextStep: "Откройте медиаплан и завершите его согласование.",
    retryable: false,
  },
  PUBLICATION_PLAN_SOURCE_NOT_APPROVED: {
    title: "Пост пока нельзя создать",
    reason: "Версия статьи-источника больше не является утверждённой.",
    nextStep: "Проверьте источник пункта медиаплана и согласуйте нужную версию статьи.",
    retryable: false,
  },
  PUBLICATION_PLAN_PROVENANCE_REQUIRED: {
    title: "Пост пока нельзя создать",
    reason: "В пункте медиаплана не зафиксированы подтверждённые тезисы источника.",
    nextStep: "Исправьте источник и provenance пункта медиаплана.",
    retryable: false,
  },
  PUBLICATION_PLAN_ITEM_NOT_ACTIVE: {
    title: "Пост пока нельзя создать",
    reason: "Пункт медиаплана больше не является активным.",
    nextStep: "Выберите активный пункт текущего утверждённого плана.",
    retryable: false,
  },
  SOCIAL_POST_ALREADY_EXISTS: {
    title: "Пост уже создан",
    reason: "Для этого пункта медиаплана уже существует пост.",
    nextStep: "Откройте существующий пост и продолжите согласование.",
    retryable: false,
  },
  TASK_NOT_READY: {
    title: "Пост пока нельзя создать",
    reason: "Задача ещё не выполнила обязательные условия запуска.",
    nextStep: "Проверьте указанную причину и состояние пункта медиаплана.",
    retryable: false,
  },
  TASK_ALREADY_QUEUED_OR_RUNNING: {
    title: "Пост уже создаётся",
    reason: "Для этого пункта уже выполняется задача.",
    nextStep: "Откройте существующую задачу и дождитесь результата.",
    retryable: false,
  },
  WORKER_INTERRUPTED: {
    title: "Выполнение остановилось",
    reason: "Задача прервалась до завершения.",
    nextStep: "Откройте задачу, проверьте состояние и доступность повтора.",
    retryable: true,
  },
  QUEUE_ENQUEUE_FAILED: {
    title: "Задача не попала в очередь",
    reason: "Runtime не подтвердил постановку задачи.",
    nextStep: "Проверьте состояние очереди и повторите запуск, если он доступен.",
    retryable: true,
  },
  TASK_RETRY_EXHAUSTED: {
    title: "Попытки выполнения исчерпаны",
    reason: "Автоматические повторы больше не запланированы.",
    nextStep: "Разберите технические сведения задачи и устраните первопричину.",
    retryable: false,
  },
  AGENT_INACTIVE: {
    title: "Исполнитель недоступен",
    reason: "Назначенный агент не активен.",
    nextStep: "Попросите администратора проверить назначение и статус агента.",
    retryable: false,
  },
  REQUIRED_AGENT_TOOL_UNAVAILABLE: {
    title: "Не хватает инструмента для задачи",
    reason: "Назначенному агенту недоступен обязательный инструмент.",
    nextStep: "Попросите администратора проверить настройки роли агента.",
    retryable: false,
  },
};

export function presentError(error: unknown, fallback = "Не удалось выполнить действие."): UserErrorPresentation {
  const message = error instanceof Error ? error.message : "";
  const code = error instanceof ApiError ? error.code : undefined;
  const mapped = code ? ERROR_HELP[code] : undefined;
  if (mapped) return { ...mapped, code, technicalMessage: code === "FEEDBACK_ANALYSIS_REPAIR_EXHAUSTED" ? undefined : message || undefined };
  if (error instanceof ApiError && error.status === 401 && (!code || code === "AUTHENTICATION_REQUIRED")) {
    return {
      title: "Требуется вход",
      reason: "Сеанс завершился или вы ещё не вошли в приложение.",
      nextStep: "Войдите в новой вкладке, затем вернитесь сюда и повторите действие.",
      retryable: true,
      signInRequired: true,
      code,
    };
  }
  if (error instanceof TypeError && /fetch|network/i.test(message)) {
    return {
      title: fallback,
      reason: "Не удалось связаться с API приложения. Проверьте соединение с сервером.",
      nextStep: "Проверьте соединение с приложением и повторите попытку.",
      retryable: true,
      technicalMessage: message || undefined,
    };
  }
  if (error instanceof ApiError && error.status === 403) {
    return {
      title: fallback,
      reason: "У вашей роли нет доступа к этому действию.",
      nextStep: "Попросите администратора проверить права доступа.",
      retryable: false,
      code,
      technicalMessage: message || undefined,
    };
  }
  return {
    title: fallback,
    reason: "Система не смогла завершить действие.",
    nextStep: "Проверьте технические сведения и попробуйте ещё раз, если причина устранена.",
    retryable: true,
    code,
    technicalMessage: message || undefined,
  };
}

// Never display arbitrary diagnostic values from model/provider data.
export function safeAnalysisValidationCategory(value: unknown): string | undefined {
  return typeof value === "string" && ["SCHEMA_INVALID", "INTERPRETATION_INDEX_INVALID", "EVIDENCE_REF_INVALID", "OPTIMIZATION_TARGET_INVALID", "EXPERIMENT_SPEC_INVALID", "MODEL_BEHAVIOR_INVALID"].includes(value) ? value : undefined;
}
