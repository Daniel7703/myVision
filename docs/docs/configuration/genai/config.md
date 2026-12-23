---
id: genai_config
title: Configuring Generative AI
---

import ConfigTabs from "@site/src/components/ConfigTabs";
import TabItem from "@theme/TabItem";
import NavPath from "@site/src/components/NavPath";
import FaqItem from "@site/src/components/FaqItem";

## Configuration

A Generative AI provider can be configured in the global config, which will make the Generative AI features available for use. There are currently 5 native providers available to integrate with Frigate. Other providers that support the OpenAI standard API can also be used. See the OpenAI-Compatible section below.

`genai` is a map of named providers. Each key under `genai` is a name you choose, and its value is that provider's settings:

<ConfigTabs>
<TabItem value="ui">

1. Navigate to <NavPath path="Settings > Enrichments > Generative AI" />.
   - Click **Add** and enter a **Provider name**. Any name of letters, numbers, hyphens, and underscores is accepted, but it cannot be changed from the UI after the provider is created.
   - Set **Provider** to the service you are using (e.g., `ollama`)
   - Set **Base URL**, **API key**, and **Model** as required by that provider
   - Set **Roles** to the roles this provider should handle.

</TabItem>
<TabItem value="yaml">

```yaml
genai:
  my_provider: # any name you like
    provider: ollama
    base_url: http://localhost:11434
    model: qwen3-vl:4b
    roles:
      - descriptions
      - embeddings
      - chat
```

</TabItem>
</ConfigTabs>

The examples on this page all use `my_provider`, but the name is arbitrary and is only used to reference the provider elsewhere in the config (for example, `semantic_search.model`).

Each provider handles one or more **roles**: `chat`, `descriptions`, `embeddings`, and `transcribe`. A provider handles the first three by default; `transcribe` must always be listed explicitly. Each role may be assigned to exactly one provider. Define a single provider if you want it to do everything, or split the roles across several providers using the `roles` option. Not every provider supports every role; see [Provider support](#provider-support).

### Provider support

| Provider                      | Descriptions | Chat | Embeddings | Transcription |
| ----------------------------- | :----------: | :--: | :--------: | :-----------: |
| llama.cpp (`llamacpp`)        |      ✅      |  ✅  |     ✅     |      ✅       |
| Ollama (`ollama`)             |      ✅      |  ✅  |     ✅     |      ❌       |
| OpenAI (`openai`)             |      ✅      |  ✅  |     ❌     |      ✅       |
| Azure OpenAI (`azure_openai`) |      ✅      |  ✅  |     ❌     |      ✅       |
| Google Gemini (`gemini`)      |      ✅      |  ✅  |     ✅     |      ✅       |

A ✅ means Frigate can use the provider for that feature. The configured model must also support it: a vision model for descriptions and chat, a multimodal embedding model for embeddings (see [Embedding models](#embedding-models)), and an audio-capable model for transcription. Some features also need extra provider setup, covered in each provider's section below. OpenAI-compatible servers use the `openai` provider, so they follow the OpenAI row.

If the provider you choose requires an API key, you may either directly paste it in your configuration, or store it in an environment variable prefixed with `FRIGATE_`.

## Local Providers

Local providers run on your own hardware and keep all data processing private. These require a GPU or dedicated hardware for best performance.

:::warning

Running Generative AI models on CPU is not recommended, as high inference times make using Generative AI impractical.

:::

### Recommended Local Models

#### Vision models

You must use a vision-capable model with Frigate. The following models are recommended for local deployment of the `descriptions` and `chat` roles:

| Model               | Review [frame mode](/configuration/genai/genai_review#frame-mode) | Review [response style](/configuration/genai/genai_review#response-style) | Notes                                                                                                                                                                                                                    |
| ------------------- | ----------------------------------------------------------------- | ------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `qwen3-vl`          | `frames`                                                          | `natural`                                                                 | Strong visual and situational understanding, enhanced ability to identify smaller objects and interactions with object. Follows a sequence of frames on its own.                                                         |
| `qwen3.6`/`qwen3.8` | `frames`                                                          | `natural`                                                                 | Strong situational understanding, but missing DeepStack from qwen3-vl leading to worse performance for identifying objects in people's hand and other small details.                                                     |
| `gemma4`            | `annotated_frames`                                                | `default`                                                                 | Strong situational understanding, sometimes resorts to more vague terms like 'interacts' instead of assigning a specific action. Loses track of activity that repeats or reverses, so it benefits from annotated frames. |
| `lfm3-vl`           | `annotated_frames`                                                | `concise`                                                                 | Very efficient with fast inference, making it a good choice for less powerful hardware or high volumes of review items.                                                                                                  |

#### Embedding models

The `embeddings` role needs a different kind of model. Text queries are matched against the stored image embeddings, so the model must be trained to place images and text into the same vector space. A chat or description model will still return vectors when asked, but those vectors are not trained for retrieval and text searches will return poor matches with no error to indicate why.

| Model                | Type    | Notes                                                                                                                                                                     |
| -------------------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `embeddinggemma-2`   | `local` | Multimodal embeddings for [Semantic Search](/configuration/semantic_search#genai-provider). Strong semantic search accuracy with efficient inference on a small model.    |
| `qwen3-vl-embedding` | `local` | Multimodal embeddings for [Semantic Search](/configuration/semantic_search#genai-provider). Good performance, large model that requires strong hardware for inference.    |
| `gemini-embedding-2` | `cloud` | Multimodal embeddings for [Semantic Search](/configuration/semantic_search#genai-provider) via [Google Gemini](#google-gemini). Sends thumbnails and search text to Google. |

#### Transcription models

The `transcribe` role needs a model that accepts audio input. A text-only or vision-only model cannot serve this role. The following are recommended for local deployment of the `transcribe` role:

| Model       | Notes                                                                                                                                                                                                      |
| ----------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `qwen3-asr` | Dedicated speech recognition model covering 30 languages, and the better choice for transcription quality. It only transcribes, so it cannot be shared with the `descriptions` or `chat` roles.            |
| `gemma4`    | General multimodal model that accepts audio as well as images, so one served model can cover `transcribe` alongside the other roles. Transcript quality is below `qwen3-asr`, particularly on noisy audio. |

Both must be served by llama.cpp started with the matching audio `--mmproj`. llama.cpp only reports audio support when an audio projector is loaded. Without it Frigate sees the model as text-only and the `transcribe` role is unavailable in the UI. Frigate transcribes through the server's `/v1/audio/transcriptions` route, which llama.cpp serves for any audio-capable model.

:::info

Each model is available in multiple parameter sizes (3b, 4b, 8b, etc.). Larger sizes are more capable of complex tasks and understanding of situations, but requires more memory and computational resources. It is recommended to try multiple models and experiment to see which performs best.

:::

:::note

You should have at least 8 GB of RAM available (or VRAM if running on GPU) to run the 7B models, 16 GB to run the 13B models, and 24 GB to run the 33B models.

:::

### Model Types: Instruct vs Thinking

Vision-language models come in **instruct** variants (fine-tuned to follow instructions and respond concisely), **thinking** variants (fine-tuned for free-form, speculative reasoning), and **hybrid** variants that support both modes per request. Most modern vision-language models are hybrid.

Frigate manages reasoning per task automatically:

- **Description tasks** (object descriptions, review descriptions, review summaries) are synthesis-only and benefit from concise, direct output, so Frigate disables thinking for these calls when the model exposes a per-request toggle.
- **Chat** lets you toggle thinking on or off from the composer when the configured model supports it.

You can use a pure instruct, hybrid, or thinking-capable model with Frigate. No extra configuration is required to disable thinking for descriptions.

### llama.cpp

[llama.cpp](https://github.com/ggml-org/llama.cpp) is a C++ implementation of LLaMA that provides a high-performance inference server.

It is highly recommended to host the llama.cpp server on a machine with a discrete graphics card, or on an Apple silicon Mac for best performance.

#### Supported Models

You must use a vision capable model with Frigate. The llama.cpp server supports various vision models in GGUF format.

#### Configuration

All llama.cpp native options can be passed through `provider_options`, including `temperature`, `top_k`, `top_p`, `min_p`, `repeat_penalty`, `repeat_last_n`, `seed`, `grammar`, and more. See the [llama.cpp server documentation](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) for a complete list of available parameters.

<ConfigTabs>
<TabItem value="ui">

1. Navigate to <NavPath path="Settings > Enrichments > Generative AI" />.
   - Set **Provider** to `llamacpp`
   - Set **Base URL** to your llama.cpp server address (e.g., `http://localhost:8080`)
   - Set **Model** to the name of your model
   - Optionally, under **Provider Options**, set `context_size` to override the context size Frigate detects from the server

</TabItem>
<TabItem value="yaml">

```yaml
genai:
  my_provider:
    provider: llamacpp
    base_url: http://localhost:8080
    model: your-model-name
    provider_options:
      context_size: 16000 # Optional, overrides the context size reported by the server.
```

</TabItem>
</ConfigTabs>

Frigate queries the llama.cpp server for the model's context size at startup and logs it along with the other detected capabilities. If `context_size` is set in `provider_options`, that value is always used instead, even when the server reports its own.

#### Embeddings

To serve the `embeddings` role for [Semantic Search](/configuration/semantic_search#genai-provider), start the llama.cpp server with `--embeddings`, plus `--mmproj` for image support. See the [llama.cpp server documentation](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) for details.

### Ollama

[Ollama](https://ollama.com/) allows you to self-host large language models and keep everything running locally. It is highly recommended to host this server on a machine with an Nvidia graphics card, or on a Apple silicon Mac for best performance.

Most of the 7b parameter 4-bit vision models will fit inside 8GB of VRAM. There is also a [Docker container](https://hub.docker.com/r/ollama/ollama) available.

Parallel requests also come with some caveats. You will need to set `OLLAMA_NUM_PARALLEL=1` and choose a `OLLAMA_MAX_QUEUE` and `OLLAMA_MAX_LOADED_MODELS` values that are appropriate for your hardware and preferences. See the [Ollama documentation](https://docs.ollama.com/faq#how-does-ollama-handle-concurrent-requests).

:::tip

If you are trying to use a single model for Frigate and HomeAssistant, it will need to support vision and tools calling. qwen3-VL supports vision and tools simultaneously in Ollama.

:::

Note that Frigate will not automatically download the model you specify in your config. Ollama will try to download the model but it may take longer than the timeout, so it is recommended to pull the model beforehand by running `ollama pull your_model` on your Ollama server/Docker container. The model specified in Frigate's config must match the downloaded model tag.

#### Configuration

<ConfigTabs>
<TabItem value="ui">

1. Navigate to <NavPath path="Settings > Enrichments > Generative AI" />.
   - Set **Provider** to `ollama`
   - Set **Base URL** to your Ollama server address (e.g., `http://localhost:11434`)
   - Set **Model** to the model tag (e.g., `qwen3-vl:4b`)
   - Under **Provider Options**, set `keep_alive` (e.g., `-1`) and `options.num_ctx` to match your desired context size

</TabItem>
<TabItem value="yaml">

```yaml
genai:
  my_provider:
    provider: ollama
    base_url: http://localhost:11434
    model: qwen3-vl:4b
    provider_options: # other Ollama client options can be defined
      keep_alive: -1
      options:
        num_ctx: 8192 # make sure the context matches other services that are using ollama
```

</TabItem>
</ConfigTabs>

#### Embeddings

Ollama can serve the `embeddings` role for [Semantic Search](/configuration/semantic_search#genai-provider). Embedding images requires Ollama 0.40.1 or newer and an embedding model with a vision encoder, such as `embeddinggemma-2:440m`. For a saved provider, the UI hides the role unless Ollama reports its model as an embedding model. Use a separate provider entry for the embedding model rather than adding the role to a vision chat model.

### OpenAI-Compatible

Frigate supports any provider that implements the OpenAI API standard. This includes self-hosted solutions like [vLLM](https://docs.vllm.ai/), [LocalAI](https://localai.io/), and other OpenAI-compatible servers.

:::tip

Frigate reads the model's context size from the server when it is reported (such as by vLLM or OpenRouter). For OpenAI-compatible servers (such as llama.cpp) that don't expose the configured context size in the API response, you can manually specify the context size in `provider_options`:

```yaml
genai:
  my_provider:
    provider: openai
    base_url: http://your-llama-server
    model: your-model-name
    provider_options:
      context_size: 8192 # Specify the configured context size
```

This ensures Frigate uses the correct context window size when generating prompts.

:::

#### Configuration

<ConfigTabs>
<TabItem value="ui">

1. Navigate to <NavPath path="Settings > Enrichments > Generative AI" />.
   - Set **Provider** to `openai`
   - Set **Base URL** to your server address (e.g., `http://your-server:port`)
   - Set **API key** if required by your server
   - Set **Model** to the model name

</TabItem>
<TabItem value="yaml">

```yaml
genai:
  my_provider:
    provider: openai
    base_url: http://your-server:port
    api_key: your-api-key # May not be required for local servers
    model: your-model-name
```

</TabItem>
</ConfigTabs>

To use a different OpenAI-compatible API endpoint, set the `OPENAI_BASE_URL` environment variable to your provider's API URL.

## Cloud Providers

Cloud providers run on remote infrastructure and require an API key for authentication. These services handle all model inference on their servers.

:::info

Cloud Generative AI providers require an active internet connection to send images and prompts for processing. Local providers like llama.cpp and Ollama (with local models) do not require internet. See [Network Requirements](/myVision/network_requirements#generative-ai) for details.

:::

### Ollama Cloud

Ollama also supports [cloud models](https://ollama.com/cloud), where model inference is performed in the cloud. You can connect directly to Ollama Cloud by setting `base_url` to `https://ollama.com` and providing an API key. Alternatively, you can run Ollama locally and use a cloud model name so your local instance forwards requests to the cloud. For more details, see the Ollama cloud model [docs](https://docs.ollama.com/cloud).

#### Configuration

<ConfigTabs>
<TabItem value="ui">

1. Navigate to <NavPath path="Settings > Enrichments > Generative AI" />.
   - Set **Provider** to `ollama`
   - Set **Base URL** to your local Ollama address (e.g., `http://localhost:11434`) or `https://ollama.com` for direct cloud inference
   - Set **API key** if required by your endpoint (e.g., when using `https://ollama.com`)
   - Set **Model** to the cloud model name

</TabItem>
<TabItem value="yaml">

```yaml
genai:
  my_provider:
    provider: ollama
    base_url: http://localhost:11434
    model: cloud-model-name
```

or when using Ollama Cloud directly

```yaml
genai:
  my_provider:
    provider: ollama
    base_url: https://ollama.com
    model: cloud-model-name
    api_key: your-api-key
```

</TabItem>
</ConfigTabs>

### Google Gemini

Google Gemini has a [free tier](https://ai.google.dev/pricing) for the API, however the limits may not be sufficient for standard Frigate usage. Choose a plan appropriate for your installation.

#### Supported Models

You must use a vision capable model with Frigate. Current model variants can be found [in their documentation](https://ai.google.dev/gemini-api/docs/models/gemini).

#### Get API Key

To start using Gemini, you must first get an API key from [Google AI Studio](https://aistudio.google.com).

1. Accept the Terms of Service
2. Click "Get API Key" from the right hand navigation
3. Click "Create API key in new project"
4. Copy the API key for use in your config

#### Configuration

<ConfigTabs>
<TabItem value="ui">

1. Navigate to <NavPath path="Settings > Enrichments > Generative AI" />.
   - Set **Provider** to `gemini`
   - Set **API key** to your Gemini API key (or use an environment variable such as `{FRIGATE_GEMINI_API_KEY}`)
   - Set **Model** to the desired model (e.g., `gemini-3.5-flash-lite`)

</TabItem>
<TabItem value="yaml">

```yaml
genai:
  my_provider:
    provider: gemini
    api_key: "{FRIGATE_GEMINI_API_KEY}"
    model: gemini-3.5-flash-lite
```

</TabItem>
</ConfigTabs>

:::tip

Gemini 3.x models charge a (roughly) flat ~1,100 tokens per image regardless of resolution, so a 180p preview frame costs the same as a 480p recording frame. Set the review [image source](/configuration/genai/genai_review#image-source) to `recordings` to send higher quality frames at no extra cost, as long as recordings are enabled for the camera.

:::

:::note

To use a different Gemini-compatible API endpoint, set the `provider_options` with the `base_url` key to your provider's API URL. For example:

```yaml {5,6}
genai:
  my_provider:
    provider: gemini
    ...
    provider_options:
      base_url: https://...
```

Other HTTP options are available, see the [python-genai documentation](https://github.com/googleapis/python-genai).

:::

#### Embeddings

Gemini can serve the `embeddings` role for [Semantic Search](/configuration/semantic_search#genai-provider) with a multimodal embedding model such as `gemini-embedding-2`. Give that model its own provider entry.

Reindexing sends every stored thumbnail to Google and uses API quota. See [Network Requirements](/myVision/network_requirements#generative-ai).

```yaml
genai:
  gemini_embeddings:
    provider: gemini
    api_key: "{FRIGATE_GEMINI_API_KEY}"
    model: gemini-embedding-2
    roles:
      - embeddings

semantic_search:
  enabled: True
  model: gemini_embeddings
```

### OpenAI

OpenAI does not have a free tier for their API.

#### Supported Models

You must use a vision capable model with Frigate. Current model variants can be found [in their documentation](https://platform.openai.com/docs/models).

#### Get API Key

To start using OpenAI, you must first [create an API key](https://platform.openai.com/api-keys) and [configure billing](https://platform.openai.com/settings/organization/billing/overview).

#### Configuration

<ConfigTabs>
<TabItem value="ui">

1. Navigate to <NavPath path="Settings > Enrichments > Generative AI" />.
   - Set **Provider** to `openai`
   - Set **API key** to your OpenAI API key (or use an environment variable such as `{FRIGATE_OPENAI_API_KEY}`)
   - Set **Model** to the desired model (e.g., `gpt-4o`)

</TabItem>
<TabItem value="yaml">

```yaml
genai:
  my_provider:
    provider: openai
    api_key: "{FRIGATE_OPENAI_API_KEY}"
    model: gpt-4o
```

</TabItem>
</ConfigTabs>

:::note

To use a different OpenAI-compatible API endpoint, set the `OPENAI_BASE_URL` environment variable to your provider's API URL.

:::

:::tip

Frigate reads the model's context size from the server when it is reported (such as by vLLM or OpenRouter). For OpenAI-compatible servers (such as llama.cpp) that don't expose the configured context size in the API response, you can manually specify the context size in `provider_options`:

```yaml {6,7}
genai:
  my_provider:
    provider: openai
    base_url: http://your-llama-server
    model: your-model-name
    provider_options:
      context_size: 8192 # Specify the configured context size
```

This ensures Frigate uses the correct context window size when generating prompts.

:::

### Azure OpenAI

Microsoft offers several vision models through Azure OpenAI. A subscription is required.

#### Supported Models

You must use a vision capable model with Frigate. Current model variants can be found [in their documentation](https://learn.microsoft.com/en-us/azure/ai-services/openai/concepts/models).

#### Create Resource and Get API Key

To start using Azure OpenAI, you must first [create a resource](https://learn.microsoft.com/azure/cognitive-services/openai/how-to/create-resource?pivots=web-portal#create-a-resource). You'll need your API key, model name, and resource URL, which must include the `api-version` parameter (see the example below).

#### Configuration

<ConfigTabs>
<TabItem value="ui">

1. Navigate to <NavPath path="Settings > Enrichments > Generative AI" />.
   - Set **Provider** to `azure_openai`
   - Set **Base URL** to your Azure resource URL including the `api-version` parameter (e.g., `https://instance.cognitiveservices.azure.com/openai/responses?api-version=2025-04-01-preview`)
   - Set **Model** to your deployed model name (e.g., `gpt-5-mini`)
   - Set **API key** to your Azure OpenAI API key (or use an environment variable such as `{FRIGATE_OPENAI_API_KEY}`)

</TabItem>
<TabItem value="yaml">

```yaml
genai:
  my_provider:
    provider: azure_openai
    base_url: https://instance.cognitiveservices.azure.com/openai/responses?api-version=2025-04-01-preview
    model: gpt-5-mini
    api_key: "{FRIGATE_OPENAI_API_KEY}"
```

</TabItem>
</ConfigTabs>

## Chat agent harness

Chat answers with Frigate's built-in tool loop by default: the model is given the chat tools, and Frigate runs the calls it asks for. An optional **agent harness** replaces that loop with an agent that plans its own work, breaks a request into steps, calls tools, remembers what it learned, and shows its work as collapsible thinking blocks.

The harness runs as a separate container, so no agent framework is installed into Frigate. Frigate defines the contract, exposes the chat tools over MCP, and creates a short-lived run token for every run. See [`docker/chat-agent/README.md`](https://github.com/blakeblackshear/frigate/tree/dev/docker/chat-agent) for how to build and run the sidecar, including the skills mount and the network assumptions.

```yaml
chat:
  harness:
    # Required to turn the harness on: it is off by default
    enabled: True
    # Required when enabled: base URL of the sidecar
    url: http://chat-agent:8000
    # Optional: which prebuilt agent answers requests (default: shown below)
    # "react" is the general purpose agent, "deep" also plans its work in steps
    agent: react
    # Optional: what a run may do (default: shown below)
    # "readonly" only offers read tools, "full" also offers write tools, which
    # still pause for approval
    mode: readonly
    # Optional: address and port of the MCP tool endpoint the harness calls
    # back on. It must never be Frigate's internal port (default: shown below)
    mcp_host: 0.0.0.0
    mcp_port: 5002
    # Optional: full URL the harness reaches the MCP endpoint at
    # (default: http://127.0.0.1:<mcp_port>/mcp, which only works when the
    # sidecar can reach Frigate on 127.0.0.1)
    mcp_url: ""
```

A run is always scoped to the user who started it: it acts as that user, only sees the cameras that user may see, and only offers the tools its permission mode allows. A write tool call still pauses for approval, even in `full` mode.

Chat uses the model configured for the `chat` role in Generative AI. The model selector at the bottom of the chat window sends an optional per-request model, so a user can switch models without changing the configuration. For an OpenAI-compatible chat provider, Frigate sends the selected model, its base URL, and its key to the harness for that run. Azure OpenAI and native Gemini endpoints cannot be used by the sidecar this way, so those configurations keep using the sidecar's environment model.

The legacy `chat.harness.model` and `chat.harness.runtime` fields are deprecated. Frigate still accepts them so older configurations load, but it ignores them and the settings page no longer shows them. Generation parameters come from the sidecar defaults.

The chat settings choose the agent and the permission mode for each message, and a choice there overrides `chat.harness.agent` and `chat.harness.mode` for that run. The chat window always sends its own selection, so the configuration values are the defaults for a request that does not name one. A paused run keeps the agent and mode it was created with.

A paused write tool call shows the tool and the arguments it would run with, and offers approve, always allow, and reject. Approve runs the call once. **Always allow** adds the tool to a policy Frigate keeps on the server for that user, so later calls to it run without asking. The policy is stored per user in the config directory, so it survives a restart and is the same in every browser. The chat settings list the tools in it and can clear it, and only tools that change state can be added to it.

Both directions of the connection matter. Frigate must be able to reach `chat.harness.url`, and the sidecar must be able to reach `chat.harness.mcp_url`. Do not give the sidecar a route to Frigate's internal port, which is equivalent to admin.

Changing the harness settings takes effect on the next run after a config reload, so a paused run keeps the settings it was created with.

If the harness is unreachable, times out, or answers with something Frigate cannot parse, chat does not break. The request is answered by the built-in tool loop, and the response carries a notice that agent mode was unavailable.

## Agent skills

A **skill** is a folder of instructions the agent may load when a request needs it. Only the skill name and its description stay in the agent's context, so the agent sees what a skill is for without paying for its contents until it decides to use it. Skills need agent mode: the built-in tool loop does not read them.

A skill is a directory that holds a `SKILL.md` file. The front matter must set `name` and `description`, and the rest of the file is the instructions the agent reads when it uses the skill. The name the agent sees is the **directory name**, not the `name` in the front matter.

```md title="chat_skills/night-watch/SKILL.md"
---
name: night-watch
description: Answer questions about what happened overnight, from a single camera or from every camera.
---

# Night watch

1. Turn the time range the user asked about into a start and an end time.
2. Search that range with `mcp_frigate_search_objects`, narrowest first.
3. Answer with what was found, and say which cameras and time range were searched.
```

Skills are read from two places:

- `<config>/chat_skills`, the directory you own.
- `skills/` in the Frigate repository, the skills that ship with Frigate.

A skill in `<config>/chat_skills` shadows a shipped skill with the same directory name, so you can adjust a shipped skill without editing the repository.

By default a run may use every installed skill. Name the ones a run may use to keep the rest out of the agent's context:

```yaml
chat:
  skills:
    # Optional: names of the skills a run may use (default: shown below)
    # Empty allows every installed skill. A name that is not installed is ignored.
    enabled: []
```

Skills are re-read for every run, so adding, editing or removing a skill takes effect on the next message, with no restart. A skill that is missing its `description` is skipped with a warning in the log, and the rest keep working.

A skill name is a single directory name. Names that contain a path separator, `..`, or an absolute path are refused, a directory that resolves outside its skills root through a symlink is skipped, and the sidecar refuses to start when a skills root holds `.jwt_secret` or either database filename (`myVision.db` or the legacy `frigate.db`), so a mistake cannot expose the config root.

The sidecar only sees the skills it can mount. `FRIGATE_HARNESS_SKILLS_DIRS` is a comma separated list and the first root that holds a skill name wins, so put `<config>/chat_skills` first. The skills that ship with Frigate are not inside the sidecar image: mount `skills/` as well if you want the agent to use them.

### Optional manifest fields

The front matter may declare three more fields, and all three are optional: `version`, `parameters`, and `capabilities`. A skill that declares none of them is unchanged, and a field Frigate does not know is ignored, so a skill that carries metadata for another tool stays valid.

The type of a skill follows from `capabilities` alone, and there is no `type` field:

- A skill that declares `capabilities` is a **process skill**. The executable skill runtime carries it and it reaches the agent as an ordinary chat tool, so its body is never loaded as instructions and its name is never sent to the agent as a prompt skill.
- A skill that declares no `capabilities` stays a **prompt skill**, even when it declares `version` or `parameters`. Its name and description stay in the context, its body is loaded when the agent uses it, and `chat.skills.enabled` keeps choosing it by name.

`version` is a quoted version identifier: one to four numeric components, with an optional pre-release and build suffix, such as `"1"`, `"1.2"`, `"2.0.0"`, or `"1.0.0-rc.1"`. Quote it. An unquoted `1.2` is a YAML number and is refused instead of being guessed at.

`capabilities` is a list of at least one capability name. Every entry has to be non-empty text, and the same name cannot be listed twice.

`parameters` is a list of declarations, and every declaration needs three keys:

- `name`: an identifier that starts with a letter or `_`, continues with letters, digits, `_`, or `-`, and is at most 64 characters. One skill cannot declare the same name twice.
- `type`: one of `string`, `integer`, `number`, `boolean`, `array`, and `object`.
- `required`: `true` or `false`. Text such as `"yes"` and numbers are refused.

A declaration may add:

- `description`: text shown next to the field in the settings page.
- `default`: the value used when none was saved. It has to satisfy the whole declaration, and a required parameter may declare one.
- `choices`: the values that are allowed. Every choice has to satisfy the declared type and constraints.
- `minimum` and `maximum`: the range of an `integer` or a `number`. `minimum` cannot be above `maximum`.
- `min_length` and `max_length`: the length of a `string` or an `array`. `min_length` cannot be above `max_length`.
- `items`: the type every entry of an `array` has to have.

A constraint a type does not support fails the skill, so `minimum` on a `string` or `items` on an `integer` is refused rather than ignored. Keys Frigate does not know inside a declaration are ignored.

Values an admin saves for a parameter live in a dedicated store inside the user skills root, one file per skill, and never in `config.yml` and never in a skill directory. The shipped `skills/` root is never written.

A prompt skill may declare parameters:

```md title="chat_skills/driveway-check/SKILL.md"
---
name: driveway-check
description: Check whether a vehicle is in the driveway, with a sensitivity an admin chooses.
version: "1.1.0"
parameters:
  - name: threshold
    type: number
    required: true
    description: How sensitive the check is.
    minimum: 0.1
    maximum: 0.9
    default: 0.5
  - name: mode
    type: string
    required: false
    choices: [fast, slow]
    default: fast
---

# Driveway check

1. Read the most recent snapshot of the driveway camera.
2. Compare what is in it with `threshold`, using `mode` to choose how many frames to look at.
3. Answer with what was found and which camera was checked.
```

A process skill declares the capabilities it needs in the same way:

```md title="chat_skills/clip-notes/SKILL.md"
---
name: clip-notes
description: Summarize a clip an admin grants to the skill.
version: "1.0.0"
capabilities:
  - file_inputs
parameters:
  - name: detail
    type: string
    required: false
    choices: [brief, full]
    default: brief
---

# Clip notes

This skill runs as its own process. The body documents what the skill does for the person who installs it, and is never shown to the agent.
```

When `version`, `parameters`, or `capabilities` is not valid, the skill fails to load exactly like a skill without a `description`: Frigate skips it, logs a warning that names the directory and the reason, and keeps every other skill. The reason names the field or the parameter and says what is wrong with it. It never repeats the body of `SKILL.md`, a declared value, or anything from the config root. A failed skill is not offered to a run and is not shown as something that can be enabled, and it still owns its name in the root that provides it, so a skill in the other root cannot silently take its place.

### Creating skills in chat

An admin can ask the agent to save a repeatable procedure as a skill. The agent uses three write tools: `create_skill`, `update_skill`, and `delete_skill`. They write only to `<config>/chat_skills`; the shipped `skills/` directory is read only. Because they are write tools, they are hidden in read only mode and follow the approval setting in full mode. The admin role is checked again when the tool runs, so an always allow rule cannot skip it.

The agent supplies a name, a description, and the Markdown body. Frigate writes the front matter, so the name and description always match the directory and the listing. Limits:

- A name is 1 to 64 characters from `a-z`, `A-Z`, `0-9`, `_`, and `-`.
- A description is 1 to 500 characters after trimming.
- A body is 1 byte to 64 KiB after trimming and must not contain a NUL byte.
- The generated `SKILL.md` may not exceed 128 KiB.

The write tools only ever produce a prompt skill. They refuse an argument other than the name, the description, and the body, a body that opens with a shebang, a description or a body that declares `capabilities`, and an update of a skill whose front matter already declares `version`, `parameters`, or `capabilities`. A refused request leaves the disk unchanged, so the agent cannot turn a skill into a process skill.

A create is refused when the name already exists in either skills root. An update changes only a user skill and only the fields provided. A delete is idempotent when the user skill is already gone, refuses a shipped skill, and refuses a directory that holds anything besides `SKILL.md`, so extra files are never deleted silently. The tools do not rename a skill; create the new name and delete the old one instead.

Writes use a temporary file in the same directory, then an atomic replace, so a failed write leaves the previous `SKILL.md` intact. A newly created directory is removed when its first write fails.

When `chat.skills.enabled` is not empty, creating a skill appends its name and deleting it removes the name. The file and the enabled list are kept together: if the list cannot be saved after a create, the new file is removed; if the file cannot be deleted, the list is restored. An empty list means every skill is enabled, so no config write is needed.

Each create, update, and delete is logged with the operator, the action, the skill name, and the body size. The body and the description are never written to the log.

For the agent to use a skill it just created, the sidecar must read the same directory. Mount `<config>/chat_skills` at the first path in `FRIGATE_HARNESS_SKILLS_DIRS`. A read only mount is enough because Frigate performs the write. If the two paths differ, the tool result includes a hint with both paths.

## Chat artifacts

The chat agent can leave results behind as **artifacts**. An artifact is a file tied to a conversation, listed under the assistant message that produced it. Selecting the link opens a panel on the right side of the page, and the panel can be closed without leaving the conversation.

Three tools create artifacts:

- `create_report` writes a Word, Excel, PDF, Markdown, YAML, or JSON report from the structure the agent provides. Reports are rendered on the server.
- `create_export` queues a recording export and registers it as a video artifact. The link stays in a preparing state until the export exists, then plays inline in the panel. Video is not copied, the artifact points at the export file.
- `get_event_video` attaches an event's recorded clip as a ready video artifact. It is read only, needs only the event id, and references the event's recordings instead of copying a file. The clip plays inline and can be downloaded like any other artifact. Events without a clip or outside the run's camera scope are rejected.

The panel previews each type without extra browser libraries: video with a player, images inline, PDF in a frame, Markdown, YAML, and JSON as text, Word as its paragraphs and tables, and Excel as sheets. Every artifact can also be downloaded, and deleted after a confirmation. Deleting an artifact removes its file and its link.

Artifacts live under `BASE_DIR/chat-artifacts/<conversation_id>/`. A conversation only exposes its artifacts to the user who owns it or to an admin, and camera access is checked again when an artifact is read. Retention and size limits are configurable:

```yaml
chat:
  artifacts:
    # Optional: allow chat tools to create artifacts (default: shown below)
    enabled: true
    # Optional: days to keep an artifact, 0 keeps it indefinitely (default: shown below)
    ttl_days: 30
    # Optional: maximum artifacts in one conversation (default: shown below)
    max_per_conversation: 100
    # Optional: maximum total megabytes in one conversation (default: shown below)
    max_total_mb: 200
    # Optional: minutes to wait for an export before the video artifact fails (default: shown below)
    video_pending_timeout_minutes: 60
```

Expired artifacts are removed when a conversation is read and when Frigate starts. A single artifact may not exceed 20 MB. Setting `ttl_days` to `0` keeps artifacts until the conversation itself is deleted.

## Camera tuning

The chat agent can help tune a camera from measured evidence. The `camera-tuning` skill, which ships with Frigate and needs agent mode, walks the agent through reading the current values, collecting health and detection evidence, applying a temporary trial, and offering a patch only when the trial improved the result.

Camera tuning is deliberately narrow. The agent may read and change only these paths:

- `motion.threshold`, `motion.contour_area`, `motion.improve_contrast`
- `detect.fps`, `detect.width`, `detect.height`
- `objects.filters.<label>.threshold`, `min_score`, `min_area`, `max_area`
- `review.alerts.cutoff_time`, `review.detections.cutoff_time`

`detect.width` and `detect.height` must be changed together. Zones, masks, `ffmpeg`, recording structure, live playback, onvif, credentials and every other field stay out of reach. Reading or changing a camera also requires camera access for the user the run acts as, and every tuning tool requires the admin role.

The tools are:

- `get_camera_config` reads the tunable values and their valid ranges.
- `get_camera_health` reports frame rate, skipped and dropped detection percentages, connection quality, reconnects, stalls, and review counts for a time window.
- `apply_camera_trial` applies a validated change in memory for the rest of the run. It does not write `config.yml`. Only one trial per camera may be active in a run.
- `end_camera_trial` ends a trial with `keep` or `discard`. `discard` puts the baseline values back in memory.
- `create_config_patch` records a reviewable YAML patch as a chat artifact. The patch shows the before and after value of every field and never writes `config.yml`.

A trial is temporary by design. It expires automatically, and a run that ends while a trial is active rolls the trial back. The timeout is configurable:

```yaml
chat:
  camera_tuning:
    # Optional: minutes a trial stays active before it is rolled back (default: shown below)
    trial_timeout_minutes: 30
```

A patch is applied by an admin from its card in the chat panel, or with `POST /camera_tuning/patches/<artifact_id>/apply`. The endpoint requires admin, access to the conversation that owns the artifact, and access to the camera. Before writing, it checks that every current value still matches the value recorded in the patch. A value that changed since the patch was created returns `409 Conflict` and writes nothing. An already applied patch also returns `409 Conflict`.

When a patch is applied, `config.yml` is first copied to a timestamped backup next to it, `config.yml.bak.<UTC timestamp>`, and the five newest backups are kept. The backup is written before the configuration changes, inside the same lock, so a failed copy aborts the write. If validation fails after the write, Frigate restores the previous configuration and keeps the backup.

Fields other than `detect.fps`, `detect.width` and `detect.height` can be hot applied. A change to the detect frame rate or resolution requires a camera restart and the panel marks it as such. The side effects are the same as saving the same values in the configuration editor.

The `set_camera_state` tool uses `recordings` for the recording switch. It does not accept `motion_mask`, `object_mask` or `zone`, because those structural settings are not part of camera tuning. Live toggles that the tool has always supported keep working the same way.

## FAQ

<FaqItem id="how-do-i-debug-genai-issues" question="How do I debug GenAI issues?">

Frigate's Generative AI features are configured and enabled separately. [Review descriptions and summaries](/configuration/genai/genai_review) live under `review.genai`, and [object descriptions](/configuration/genai/genai_objects) live under `objects.genai`. Configuring a provider on this page does not enable either feature, and enabling one does not enable the other. Decide which of the two is not working, then work through the steps below.

1. Confirm a provider is available and holds the `descriptions` role.
   - Review descriptions, review summaries, and object descriptions all use the provider that has the `descriptions` role assigned in <NavPath path="Settings > Enrichments > Generative AI > Roles" /> (`genai.<provider>.roles`).
   - A provider is contacted the first time one of its roles is actually used. A provider holding the `embeddings` role for semantic search is initialized during startup, while a `descriptions` provider is not initialized until the first description is requested, which may be well after boot.
   - In <NavPath path="Settings > Enrichments > Generative AI" />, use **Refresh models** next to the model field. It queries the provider for its model list and is a quick way to verify that the base URL, API key, and network path between Frigate and your provider are correct.

2. Confirm the feature you expect is actually enabled.
   - Object descriptions are disabled by default. Turn on <NavPath path="Settings > Global configuration > Objects > GenAI object config > Enable GenAI" /> (`objects.genai.enabled`), either globally or per camera. This is the most common reason custom prompts appear to be ignored while review summaries are still being generated.
   - Review descriptions are disabled by default. Turn on <NavPath path="Settings > Global configuration > Review > GenAI config > Enable GenAI descriptions" /> (`review.genai.enabled`). Once enabled, alerts are described by default but detections are not, so a detection-only review item will never get a summary unless **Enable GenAI for detections** (`review.genai.detections`) is also on.

3. If object descriptions are never requested, check the filters that skip generation.
   - <NavPath path="Settings > Global configuration > Objects > GenAI object config > GenAI objects" /> (`objects.genai.objects`) limits generation to specific labels, and **Required zones** (`objects.genai.required_zones`) requires the object to have entered one of those zones. If either is set and does not match, Frigate skips the request silently.
   - Thumbnails are only collected while an object is moving. Objects that go stationary early contribute fewer frames.
   - **Use snapshots** (`objects.genai.use_snapshot`) requires snapshots to be enabled for the camera. If the snapshot cannot be read, Frigate logs `Cannot load snapshot for <id>, file not found` and no description is generated.
   - **Send on end** (`objects.genai.send_triggers.tracked_object_end`) is on by default. If you have turned it off in favor of **Early GenAI trigger** (`objects.genai.send_triggers.after_significant_updates`), descriptions are only requested once that number of updates is reached.

4. Enable debug logs to see exactly what Frigate is doing. Restart Frigate after this change. The next step also requires a restart, so turn both on at the same time to avoid restarting twice.

   ```yaml
   logger:
     default: info
     logs:
       # highlight-start
       myVision.genai: debug
       myVision.data_processing.post.object_descriptions: debug
       myVision.data_processing.post.review_descriptions: debug
       # highlight-end
   ```

5. Save the exact images and prompts that were sent to your provider.
   - Turn on **Save thumbnails** for the feature you are debugging (`review.genai.debug_save_thumbnails` or `objects.genai.debug_save_thumbnails`). Both features write to `/media/frigate/clips/genai-requests/`, and these files are admin-only.
   - Review descriptions write `genai-requests/<review_id>/` containing the numbered frames that were sent, plus `prompt.txt` and `response.txt` with the exact prompt and the raw, unparsed model response.
   - Review summary reports write `genai-requests/<start_ts>-<end_ts>/prompt.txt` and `response.txt`. No images are involved, since a report summarizes existing review descriptions.
   - Object descriptions write `genai-requests/<event_id>/` containing the numbered thumbnails. The prompt for object descriptions is not written to a file, it is only visible in the debug logs from step 4.
   - Look at the saved images before blaming the model. If the object is small, blurry, or out of frame, no prompt will fix the result. For object descriptions, consider turning on **Use snapshots** (`objects.genai.use_snapshot`) to send a higher quality image. For review items, consider setting **Review image source** (`review.genai.image_source`) to `recordings` for 480p frames instead of the lower resolution preview frames.

<ConfigTabs>
<TabItem value="ui">

For review descriptions, navigate to <NavPath path="Settings > Global configuration > Review" /> and set **GenAI config > Save thumbnails** to on.

For object descriptions, navigate to <NavPath path="Settings > Global configuration > Objects" />, expand **GenAI object config**, and set **Save thumbnails** to on.

</TabItem>
<TabItem value="yaml">

```yaml
review:
  genai:
    enabled: true
    # highlight-next-line
    debug_save_thumbnails: true

objects:
  genai:
    enabled: true
    # highlight-next-line
    debug_save_thumbnails: true
```

</TabItem>
</ConfigTabs>

6. Verify the prompt is what you think it is.
   - Object description prompts are the ones you control directly. A camera-level <NavPath path="Settings > Camera configuration > Objects > GenAI object config > Caption prompt" /> (`objects.genai.prompt`) overrides the global one, and an entry in **Object prompts** (`objects.genai.object_prompts`) for a label overrides both for that label. Only `{label}`, `{sub_label}`, and `{camera}` are substituted. The **Caption prompt** field has a **Polish** button that asks the chat model to rewrite it into structured Markdown; review the preview before applying it. Polishing sends the interface language's English name (for example `Simplified Chinese`) instead of the UI language code, disables the button with a loading hint while roles load, and offers **Retry** when the role request fails.
   - Review description prompts are built by Frigate and request a structured JSON response, so they are not fully replaceable. The parts you control are <NavPath path="Settings > Global configuration > Review > GenAI config > Activity context prompt" /> (`review.genai.activity_context_prompt`) and **Additional concerns** (`review.genai.additional_concerns`), which follows it in the same section. **Custom activity scenes** (`review.genai.activity_context_templates`) come last in that section. Keep the activity context prompt general, since overly specific rules will sway the model's threat level scoring. **Preferred language** is a dropdown that matches the UI language list, and **Response style** labels are shown in the current interface language.

7. If descriptions are generated but the results are poor or inconsistent, look at the model and the context window.
   - Empty fields, missing `shortSummary` values, or `Failed to parse review description` errors usually mean the model is not following the requested JSON schema. Smaller models struggle with structured output. Try a larger parameter size or one of the [recommended models](#recommended-local-models).
   - Frigate calculates how many frames to send from the context size the provider reports. If your server reports a different value than it is actually running with, frames will be truncated or the request will fail. Pin the value by adding `context_size` under <NavPath path="Settings > Enrichments > Generative AI > Provider options" /> (`genai.<provider>.provider_options`), and for Ollama also confirm `options.num_ctx` there matches the context you have configured.
   - Check **Review Description Speed** and **Object Description Speed** in <NavPath path="Health and Metrics > Enrichments" />. If inference takes tens of seconds, requests will queue behind each other and descriptions will appear to stop. For Ollama, review `OLLAMA_NUM_PARALLEL`, `OLLAMA_MAX_QUEUE`, and `OLLAMA_MAX_LOADED_MODELS` so that concurrent requests from Frigate are handled the way you expect.

</FaqItem>
