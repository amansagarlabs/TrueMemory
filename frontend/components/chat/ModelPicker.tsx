"use client";

import { MODELS, type Model } from "@/components/chat/types";

interface Props {
  selected: Model | null;
  onSelect: (model: Model) => void;
}

export default function ModelPicker({ onSelect }: Props) {
  return (
    <button
      type="button"
      onClick={() => onSelect(MODELS[0])}
      title={MODELS[0].description}
      aria-label={MODELS[0].name}
      className="flex min-h-9 items-center rounded-full border border-[var(--chat-border)] bg-[var(--chat-background)] px-3 text-xs font-semibold text-[var(--chat-muted-foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--chat-focus)]"
    >
      {MODELS[0].name}
    </button>
  );
}
