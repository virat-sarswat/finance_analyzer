import api from "./client";

export interface ChatMessage {
  role: "user" | "assistant";
  text: string;
}

export const sendChatMessage = (message: string, history: ChatMessage[]) =>
  api.post<{ reply: string }>("/chat", { message, history }).then((r) => r.data.reply);
