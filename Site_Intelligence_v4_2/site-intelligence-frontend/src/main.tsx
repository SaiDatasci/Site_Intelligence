import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import SiteIntelligence from "./components/site-intelligence/SiteIntelligence";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <SiteIntelligence />
  </StrictMode>,
);
