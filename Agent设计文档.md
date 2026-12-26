# Agent设计文档

## 领域层设计

### session.py

包含**session**，**UserMessage**，**AssistantMessage**，**ToolCall**，**ToolResult**，**Message**

- session：包含`id`，类型为`str`，用于区分对话。`messages`，类型为`list[Message]`。包含`append(message：Message)`方法，接收参数`message：Message`，返回值为`None`

- UserMessage：包含`text`，类型为`str`，用于接收前端发来的用户输入信息
- AssistantMessage：包含`text`，类型为`str`。`tool_calls`，类型为`tuple[ToolCall]`，记录工具调用
- ToolCall：包含`id`，类型为`str`。`tool_name`，类型为`str`，用于记录工具名称。`arguments`，类型为`dict[str,Any]`，用于记录调用工具的参数
- ToolResult：包含`tool_call_id`，类型为`str`，用于说明是哪次工具调用的结果。`content`，类型为`str`，说明工具调用结果
- Message：包括UserMessage、AssistantMessage和ToolResult

### tool.py

包含**Tool**，有`name`，类型为`str`，工具名称。`descriptions`，类型为`str`，用于描述工具作用。`parameters`，类型为`dict[str,Any]`，用于描述调用工具所需的参数。`execute(arguments:dict[str,Any]):str`，输入是工具所需的参数，输出是`ToolResult`中的`content`

### context.py

包含**Context**，包含`instruction`，类型为`str`，告诉模型这次要做什么、遵守什么规则。`tools`，类型为`list[Tool]`，告诉模型可用工具。`messages`，类型为`list[Message]`，告诉模型历史信息。`output_type`，类型为`type[0]`，告诉模型要返回的对象类型，`type[0]`表示`AssistantMessage`，`type[1]`表示`缺少内容`。可以扩展加入`memory`，用于存储记忆。扩展加入`agents_md`

### roles.py

包含**Assistant**，**ToolCallReviewer**和**Decision**。

- Assistant：包含`instruction`，类型为`str`。`tools`，类型为`list[Tool]`，告诉模型可用工具。`context(session: Session): Context[AssistantMessage]`
- ToolCallReviewer：包含`instruction`，类型为`str`。`context(session: Session, call: ToolCall): Context[Decision]`
- Decision：包含`should_allow`，类型为`bool`，表示这次工具能不能执行。`reason`，类型为`str`或者`None`，当被拒绝时用于记录被拒绝的原因。被拒绝时这个`reason`会作为`ToolResult`的`content`还给模型

## 应用层设计

### ports.py

包含**ModelClient**，**ModelSettings**，**Effort**，**SessionStore**

- SessionStore（接口）：包含`list()`方法，返回值为`list[Session]`。`save(session:Session)`方法，返回值为`None`。`load(session_id:str)`，返回值为`Session`

- ModelClient（接口）：包含`generate(context:Context[0], model-settings: ModelSettings): 0`，传入参数为`context`和需要的模型参数，返回`context`里面的`output_type`执行的类型

- ModelSettings：包含`model_id`，类型为`str`。`effort`，类型为`Effort`。

- Effort定位六档：包括`0ff`，`Low`，`Medium`，`High`，`Xhigh`，`Max`

### service.py

  包含**AgentService**用于包装整个流程。它需要包含如下信息

```
model_client: ModelClient
session_store: SessionStore
assistant: Assistant
reviewer: ToolCallReviewer
assistant_model_settings: ModelSettings  # 使用较强的模型，更高的思考强度
reviewer_model_settings: ModelSettings # 使用较弱的模型，取消思考强度
max_iterations: int
# 下面定义出在前端中需要的各项功能
new_session(): Session
list_session(): list[Session]
chat(session_id: str, user_message: str): list[Message]
```



## 适配层设计

### deepseek_client.py

包含**DeepseekClient**，实现ModelClient接口，需要在这里实现调用Deepseek的相关模型，包括base_url，api_key，已经将我们定义的思考强度与Deepseek模型的不同状态进行对应。

### jsonl.py

包含**JsonSessionStore**，用于实现SessionStore接口中定义的方法，同时新增`root`字段，用于记录对话存储路径

### bash.py

实现`BashTool(Tool)`，类似于下面的伪代码

```
name = "bash"
descriptions = "执行一条bash命令，返回它的输出"
parameters = {"command": "要执行的命令"}
execute(arguments: dict[str,Any]):str
```

### web.py

包含**WebApi**，实现AgentService中的各种交互功能，伪代码如下

```
@post("/sessions")
post_session()
@get("/sessions")
get_sessions()
@post("/sessions/{session_id}/message")
post_message(session_id: str, text: str)
```

## main.py

将全部组件组装起来，实现程序运行的功能，伪代码如下：

```
model_client = DeepseekClient(base_url, api_key)
session_store = JsonSessionStore(root)
service = AgentService(...)
WebApi(service).run()
```

将领域层的实现放入domain文件夹，应用层实现放入app文件夹，适配层实现放入adapters文件夹
