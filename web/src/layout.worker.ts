import { arrange, type LayoutRequest } from "./layout";

self.onmessage = ({ data }: MessageEvent<LayoutRequest>) => {
  self.postMessage(arrange(data));
};
