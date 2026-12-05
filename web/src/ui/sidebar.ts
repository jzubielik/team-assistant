import { label, titleOf } from "../conversations";
import type { ConversationItem } from "../events";
import { h } from "./dom";

export const DELETE_NOTE = "Delete this conversation? Its messages and summary are removed; facts and preferences stay.";

export function renderConversations(
  list: HTMLElement,
  items: ConversationItem[],
  current: string | null,
  onOpen: (item: ConversationItem) => void,
  onDelete: (item: ConversationItem) => void,
): void {
  if (items.length === 0) {
    list.replaceChildren(h("li", { class: "empty-list" }, "No conversations yet"));
    return;
  }
  const now = new Date();
  list.replaceChildren(
    ...items.map((item) => {
      const button = h(
        "button",
        { class: item.session_id === current ? "conversation current" : "conversation", type: "button" },
        h("span", { class: "title" }, titleOf(item)),
        h("small", {}, label(item, now)),
      );
      button.addEventListener("click", () => onOpen(item));
      const remove = h("button", { class: "delete", type: "button", title: "Delete", "aria-label": "Delete" }, "×");
      const row = h("li", { class: "conversation-row" }, button, remove);
      remove.addEventListener("click", () => {
        const yes = h("button", { class: "confirm-delete", type: "button" }, "Delete");
        const no = h("button", { class: "cancel-delete", type: "button" }, "Cancel");
        yes.addEventListener("click", () => onDelete(item));
        no.addEventListener("click", () => row.replaceChildren(button, remove));
        row.replaceChildren(h("div", { class: "delete-confirm" }, h("p", {}, DELETE_NOTE), yes, no));
      });
      return row;
    }),
  );
}

export function conversationsUnavailable(list: HTMLElement, message: string): void {
  list.replaceChildren(h("li", { class: "empty-list" }, `Conversations unavailable: ${message}`));
}
