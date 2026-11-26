// Labels and colours shared by every page. Scenario codes come from pipeline/decision.py.
export const SCENARIOS = {
  S1: "Single clear image",
  S2: "Blurry images ignored",
  S3: "Images agree",
  S4: "Conflicting plates",
  S5: "Confident read on a poor image",
  S6: "No plate detected",
  S7: "Score too low",
  S8: "Plate format looks wrong",
  S9: "Plate service failed",
  S11: "Unreadable files",
};

export const ROUTES = { processed: "Processed", accepted: "Accepted", review: "Review", no_plate: "No plate", discarded: "Discarded", failed: "Failed" };

export const ROUTE_COLORS = { processed: "#2E6F95", accepted: "#2E7D4F", review: "#D99A00", no_plate: "#6B7785", discarded: "#7A5BA8", failed: "#B3392F" };

export const scenarioOrder = (code) => Number(code.slice(1)) || 99;
