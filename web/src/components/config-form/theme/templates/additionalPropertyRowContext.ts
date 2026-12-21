// Context shared by an additional property row and the card that is its value
import { createContext } from "react";

// A collapsed value card registers with its own row through this context so
// the row can stretch the key input to the card height. Every row provides
// its own callback, so a row only reacts to its own value card and never to
// the cards of rows nested inside that card.
export const AdditionalPropertyRowContext = createContext<
  ((cardCollapsed: boolean | undefined) => void) | null
>(null);
