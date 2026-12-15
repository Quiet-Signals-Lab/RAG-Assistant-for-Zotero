import { useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { useSettings } from "../../contexts/SettingsContext";
import { getElectronAPI } from "../../utils/electron";
import { useDesk } from "../desk/DeskContext";
import { parseGraphAction } from "./actions";

/** Carries out what the map window asks of this window. Renders nothing; drops anything it does not recognise. */
const GraphActions: React.FC = () => {
  const desk = useDesk();
  const navigate = useNavigate();
  const { settings, updateSettings } = useSettings();
  const { showItem, addPapersToContext } = desk;
  const mode = settings.interfaceMode;

  useEffect(() => {
    return getElectronAPI()?.onGraphAction((raw) => {
      const action = parseGraphAction(raw);
      if (!action || action.type === "open") return;
      if (action.type === "context") {
        addPapersToContext(action.entries, action.from);
        return;
      }
      if (mode === "chat") updateSettings({ interfaceMode: "desk" }).catch(() => undefined); // the error banner shows it
      navigate("/");
      showItem(action.itemId, action.label, action.title);
    });
  }, [mode, navigate, updateSettings, showItem, addPapersToContext]);

  return null;
};

export default GraphActions;
