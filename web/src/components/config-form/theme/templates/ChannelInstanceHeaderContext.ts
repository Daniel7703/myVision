import { createContext } from "react";

/**
 * Marks fields rendered in the header of a channel instance card, where the
 * regular split label and description would duplicate the card header.
 */
export const ChannelInstanceHeaderContext = createContext(false);
