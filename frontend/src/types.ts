export type VerificationStatus =
  | 'confirmed'
  | 'tentative'
  | 'unscheduled'
  | 'needs_review'
  | string;

export type Citation = {
  kind: 'structured' | 'document' | 'status' | string;
  document_id?: string;
  chunk_id?: string;
  title?: string;
  source_uri?: string;
  locator?: string | null;
  page_number?: number | null;
  quote?: string | null;
  verification_status?: VerificationStatus;
  occurrence_id?: string;
  note?: string;
};

export type ChatMessage = {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  citations?: Citation[];
  mode?: string;
  confidence?: string;
  streaming?: boolean;
  failed?: boolean;
  status?: string;
};

export const STATUS_LABELS: Record<string, string> = {
  confirmed: 'مؤكد',
  tentative: 'مبدئي',
  unscheduled: 'بدون موعد',
  needs_review: 'يحتاج مراجعة',
};

export const MODE_LABELS: Record<string, string> = {
  structured: 'بيانات أكاديمية',
  document: 'من الوثائق',
  mixed: 'بيانات ووثائق',
  general: 'محادثة عامة',
  clarification: 'توضيح',
  unsupported: 'لا توجد معلومات موثوقة',
};
