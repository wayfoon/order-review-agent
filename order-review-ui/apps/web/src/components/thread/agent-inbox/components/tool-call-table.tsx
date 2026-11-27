import { ToolCall } from "@langchain/core/messages/tool";
import { unknownToPrettyDate } from "../utils";

export function ToolCallTable({ toolCall }: { toolCall: ToolCall }) {
  return (
    <div className="min-w-[300px] max-w-full overflow-hidden rounded-xl border border-[#DADCE0]">
      <table className="w-full border-separate border-spacing-0 text-left text-xs">
        <thead>
          <tr>
            <th
              className="bg-[#1A73E8] px-3 py-1.5 text-[11px] font-medium text-white"
              colSpan={2}
            >
              {toolCall.name}
            </th>
          </tr>
        </thead>
        <tbody>
          {Object.entries(toolCall.args).map(([key, value], idx) => {
            let valueStr = "";
            if (["string", "number"].includes(typeof value)) {
              valueStr = value.toString();
            }

            const date = unknownToPrettyDate(value);
            if (date) {
              valueStr = date;
            }

            try {
              valueStr = valueStr || JSON.stringify(value, null);
            } catch (_) {
              // failed to stringify, just assign an empty string
              valueStr = "";
            }

            return (
              <tr
                key={key}
                className={`border-t border-[#E8EAED] ${
                  idx % 2 === 1 ? "bg-[#F4F8FD]" : "bg-white"
                }`}
              >
                <td className="w-1/3 px-3 py-1.5 font-medium text-[#1A1A1A]">
                  {key}
                </td>
                <td className="px-3 py-1.5 font-mono text-[#353841]">
                  {valueStr}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
