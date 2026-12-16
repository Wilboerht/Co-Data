import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api } from "@/shared/api";
import { fmtDateTime } from "@/shared/format";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ErrorState, Section } from "@/components/page";

export function EmailSuppressionSection() {
  const queryClient = useQueryClient();
  const [email, setEmail] = useState("");
  const [reason, setReason] = useState("");

  const query = useQuery({
    queryKey: ["email-suppressions"],
    queryFn: api.getEmailSuppressions,
  });
  const addMutation = useMutation({
    mutationFn: () =>
      api.addEmailSuppression({ email: email.trim(), reason: reason.trim() }),
    onSuccess: async () => {
      toast.success("已加入退订名单");
      setEmail("");
      setReason("");
      await queryClient.invalidateQueries({ queryKey: ["email-suppressions"] });
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "添加失败"),
  });
  const deleteMutation = useMutation({
    mutationFn: (id: number) => api.deleteEmailSuppression(id),
    onSuccess: async () => {
      toast.success("已移出退订名单");
      await queryClient.invalidateQueries({ queryKey: ["email-suppressions"] });
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "删除失败"),
  });

  const items = query.data?.items ?? [];
  return (
    <Section
      title="退订名单"
      description="名单内邮箱不会出现在可发送列表，发送前还会再次校验。"
      contentClassName="px-0"
    >
      <div className="flex flex-wrap items-end gap-2 px-4 pb-3">
        <div className="min-w-56 flex-1 space-y-2">
          <Label htmlFor="suppression-email">邮箱</Label>
          <Input
            id="suppression-email"
            type="email"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            placeholder="name@example.com"
          />
        </div>
        <div className="w-48 space-y-2">
          <Label htmlFor="suppression-reason">原因</Label>
          <Input
            id="suppression-reason"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            placeholder="选填"
          />
        </div>
        <Button
          onClick={() => addMutation.mutate()}
          disabled={addMutation.isPending || !email.trim()}
        >
          添加
        </Button>
      </div>
      {query.isLoading ? (
        <Skeleton className="mx-4 h-20" />
      ) : query.error ? (
        <div className="p-4">
          <ErrorState
            message={query.error instanceof Error ? query.error.message : "加载退订邮箱失败"}
            action={
              <Button variant="outline" size="sm" onClick={() => void query.refetch()}>
                重试
              </Button>
            }
          />
        </div>
      ) : items.length === 0 ? (
        <p className="px-4 text-sm text-muted-foreground">暂无退订邮箱。</p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>邮箱</TableHead>
              <TableHead>原因</TableHead>
              <TableHead>来源</TableHead>
              <TableHead>时间</TableHead>
              <TableHead className="text-right">操作</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {items.map((item) => (
              <TableRow key={item.id}>
                <TableCell>{item.email}</TableCell>
                <TableCell className="text-muted-foreground">
                  {item.reason || "—"}
                </TableCell>
                <TableCell className="text-muted-foreground">
                  {item.source || "—"}
                </TableCell>
                <TableCell className="text-xs text-muted-foreground">
                  {fmtDateTime(item.created_at)}
                </TableCell>
                <TableCell className="text-right">
                  <Button
                    size="icon-sm"
                    variant="ghost"
                    aria-label="移除退订邮箱"
                    onClick={() => {
                      if (window.confirm(`将 ${item.email} 移出退订名单？之后可再次被外联。`)) {
                        deleteMutation.mutate(item.id);
                      }
                    }}
                    disabled={deleteMutation.isPending}
                  >
                    <Trash2 />
                  </Button>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </Section>
  );
}
