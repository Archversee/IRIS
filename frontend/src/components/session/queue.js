// Sign-off queue (pages/SignOff.jsx, backend app/routers/signoff.py): a flight opened
// from the queue is Review with ?queue=1 -- it shows where it is in the queue, and
// signing it off opens the next waiting flight instead of going back to Sessions.
export const reviewUrl = (id) => `/sessions/${id}/review?queue=1`;
export const QUEUE_DONE_URL = "/signoff?done=1";
// Enter on the sign-off checklist (Checklist.jsx) asks the SOP panel (RuleChecksPanel.jsx) to sign off
export const SUBMIT_EVENT = "signoff:submit";
