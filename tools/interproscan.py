import os
import datetime
import multiprocessing
import math
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed

class InterproScan():
    def __init__(self, bash_path, cpu_cores=None, temp_base_dir=None):
        self.bash_path = bash_path
        
        # Get system resource information
        self.total_cores = multiprocessing.cpu_count()
        
        # Simply get available memory (GB), estimate if special tools are not available
        try:
            with open('/proc/meminfo', 'r') as f:
                lines = f.readlines()
                for line in lines:
                    if line.startswith('MemAvailable:'):
                        self.available_memory_gb = int(line.split()[1]) / 1024 / 1024  # KB to GB
                        break
                else:
                    # If MemAvailable is not present, estimate using MemFree + Buffers + Cached
                    memfree = memcached = buffers = 0
                    for line in lines:
                        if line.startswith('MemFree:'):
                            memfree = int(line.split()[1])
                        elif line.startswith('Cached:'):
                            memcached = int(line.split()[1])
                        elif line.startswith('Buffers:'):
                            buffers = int(line.split()[1])
                    self.available_memory_gb = (memfree + memcached + buffers) / 1024 / 1024
        except:
            # If reading fails, set a conservative value
            self.available_memory_gb = 8.0
        
        # Automatically detect the number of CPU cores, reserving 2-3 cores for the system
        if cpu_cores is None:
            self.cpu_cores = max(1, self.total_cores - 3)
        else:
            self.cpu_cores = min(cpu_cores, max(1, self.total_cores - 2))
        
        # Memory per InterProScan process (GB) - Pfam-only analysis uses less memory
        self.memory_per_process_gb = 4  # Reduced from 12GB since we only run Pfam
        
        # Calculate max parallel chunks based on memory
        max_parallel_by_memory = int(self.available_memory_gb * 0.8 / self.memory_per_process_gb)
        self.max_parallel_chunks = max(1, min(self.cpu_cores, max_parallel_by_memory, 128))
        
        # Set the base path for the temporary directory
        self.temp_base_dir = temp_base_dir if temp_base_dir else "/tmp"
        
        print(f"InterProScan initialized:")
        print(f"  System: {self.total_cores} cores, {self.available_memory_gb:.1f}GB available memory")
        print(f"  Configuration: Using up to {self.cpu_cores} cores")
        print(f"  Memory per process: {self.memory_per_process_gb}GB (Pfam-only mode)")
        print(f"  Max parallel chunks: {self.max_parallel_chunks}")
    
    def _calculate_optimal_parallelism(self, seq_count):
        """
        Calculate optimal parallelism strategy based on sequence count.
        
        Returns:
            (num_chunks, cores_per_chunk, strategy_name)
        """
        # Strategy selection based on sequence count
        if seq_count <= 5:
            # Very small batch: single process, use all cores
            return (1, self.cpu_cores, "single-process-multi-core")
        
        elif seq_count <= 20:
            # Small batch: few chunks, more cores per chunk
            # Target: ~3-5 sequences per chunk
            num_chunks = min(math.ceil(seq_count / 3), self.max_parallel_chunks)
            cores_per_chunk = max(1, self.cpu_cores // num_chunks)
            return (num_chunks, cores_per_chunk, "small-batch-balanced")
        
        elif seq_count <= 100:
            # Medium batch: balance between chunks and cores
            # Target: ~5-10 sequences per chunk
            num_chunks = min(math.ceil(seq_count / 5), self.max_parallel_chunks)
            cores_per_chunk = max(1, self.cpu_cores // num_chunks)
            return (num_chunks, cores_per_chunk, "medium-batch-balanced")
        
        elif seq_count <= 500:
            # Large batch: more chunks, fewer cores per chunk
            # Target: ~10-15 sequences per chunk
            num_chunks = min(math.ceil(seq_count / 10), self.max_parallel_chunks)
            cores_per_chunk = max(1, self.cpu_cores // num_chunks)
            return (num_chunks, cores_per_chunk, "large-batch-parallel")
        
        else:
            # Very large batch: maximize parallelism
            # Target: ~20 sequences per chunk, 1 core per chunk
            num_chunks = min(math.ceil(seq_count / 20), self.max_parallel_chunks)
            cores_per_chunk = max(1, self.cpu_cores // num_chunks)
            return (num_chunks, cores_per_chunk, "max-parallel")
    
    def run(self, fasta_file, goterms, pathways, save_dir, parallel_chunks=None) -> dict:
        start_time = datetime.datetime.now()
        
        # Use a faster temporary directory
        temp_dir = f"{self.temp_base_dir}/interproscan_{os.getpid()}_{int(start_time.timestamp())}"
        if not os.path.exists(temp_dir):
            os.makedirs(temp_dir)
        
        # Check the number of sequences to decide if parallel processing is needed
        seqs = self.read_fasta_to_list(fasta_file)
        seq_count = len(seqs)
        seqtype = self.is_protein_sequence(seqs)
        
        print(f"\nDetected {seq_count} sequences")
        
        # Calculate optimal parallelism if not specified
        if parallel_chunks is None:
            num_chunks, cores_per_chunk, strategy = self._calculate_optimal_parallelism(seq_count)
        else:
            num_chunks = min(parallel_chunks, self.max_parallel_chunks, seq_count)
            cores_per_chunk = max(1, self.cpu_cores // num_chunks)
            strategy = "user-specified"
        
        # Print strategy info
        total_cores_used = num_chunks * cores_per_chunk
        estimated_memory = num_chunks * self.memory_per_process_gb
        print(f"Parallelism strategy: {strategy}")
        print(f"  Chunks: {num_chunks} | Cores per chunk: {cores_per_chunk}")
        print(f"  Total CPU utilization: {total_cores_used}/{self.cpu_cores} cores ({100*total_cores_used/self.cpu_cores:.1f}%)")
        print(f"  Estimated memory usage: {estimated_memory}GB")
        
        # Execute based on strategy
        if num_chunks <= 1:
            return self._run_single(fasta_file, goterms, pathways, save_dir, temp_dir, seqtype)
        else:
            return self._run_parallel(fasta_file, goterms, pathways, save_dir, 
                                     num_chunks, temp_dir, seqtype, cores_per_chunk)
    
    def _run_single(self, fasta_file, goterms, pathways, save_dir, temp_dir, seqtype) -> dict:
        """Run InterProScan in a single thread with all available cores."""
        start_time = datetime.datetime.now()
        
        if not os.path.exists(os.path.dirname(save_dir)):
            os.makedirs(os.path.dirname(save_dir))
        
        # Use all available cores for single process
        cmd = f"{self.bash_path} -i {fasta_file} -o {save_dir} -f JSON --cpu {self.cpu_cores}"
        cmd += f" -T {temp_dir}"
        
        # Disable online pre-calculated match lookup to avoid network issues
        cmd += " -dp"
        
        # Disable residue annotation (significant performance improvement)
        cmd += " -dra"
        
        # Run only Pfam analysis
        cmd += " -appl Pfam"
        
        if goterms:
            cmd += " -goterms"
        if pathways:
            cmd += " -pa"
        if seqtype:
            cmd += " -t p"
        else:
            cmd += " -t n"
            
        print(f"Executing single-process command with {self.cpu_cores} cores")
        
        # 设置超时时间（30分钟，根据序列数量可调整）
        timeout_seconds = 1800
        
        try:
            # 使用 subprocess.run 代替 os.system，添加超时机制
            # start_new_session=True 确保子进程在新的进程组中，便于清理
            result = subprocess.run(
                cmd,
                shell=True,
                timeout=timeout_seconds,
                start_new_session=True
            )
            end_time = datetime.datetime.now()
            spend_time = (end_time - start_time).total_seconds()
            
            # Clean up the temporary directory
            self._cleanup_temp_dir(temp_dir)
            
            if result.returncode == 0 and os.path.exists(save_dir):
                print(f"InterProScan completed successfully in {spend_time:.2f} seconds")
                return {"output_dir": save_dir, "duration": spend_time}
            else:
                raise Exception(f"InterProScan failed with return code: {result.returncode}")
        
        except subprocess.TimeoutExpired as e:
            print(f"⚠️  InterProScan 超时 ({timeout_seconds}秒)，正在终止进程...")
            # subprocess.run 会自动处理超时时的进程清理
            # 不需要手动 killpg，这可能会意外终止主进程
            self._cleanup_temp_dir(temp_dir)
            return {"error": f"InterProScan timeout after {timeout_seconds} seconds"}
        
        except Exception as e:
            self._cleanup_temp_dir(temp_dir)
            return {"error": str(e)}
    
    def _run_parallel(self, fasta_file, goterms, pathways, save_dir, chunks, 
                     temp_dir, seqtype, cores_per_chunk) -> dict:
        """Run InterProScan in parallel with specified cores per chunk."""
        start_time = datetime.datetime.now()
        
        print(f"\nStarting parallel processing:")
        print(f"  {chunks} chunks × {cores_per_chunk} cores/chunk = {chunks * cores_per_chunk} total cores")
        
        # Split the FASTA file
        chunk_files = self._split_fasta(fasta_file, chunks, temp_dir)
        actual_chunks = len(chunk_files)
        
        if actual_chunks < chunks:
            # Recalculate cores per chunk if we have fewer chunks than expected
            cores_per_chunk = max(1, self.cpu_cores // actual_chunks)
            print(f"  Adjusted to {actual_chunks} chunks × {cores_per_chunk} cores/chunk")
        
        if not os.path.exists(os.path.dirname(save_dir)):
            os.makedirs(os.path.dirname(save_dir))
        
        results = []
        errors = []
        
        # 整体并行执行超时时间（每个 chunk 15分钟 + 额外缓冲）
        parallel_timeout = 900 + 120  # 17分钟
        
        # Use a thread pool for parallel execution
        with ThreadPoolExecutor(max_workers=actual_chunks) as executor:
            future_to_chunk = {}
            
            for i, chunk_file in enumerate(chunk_files):
                chunk_output = f"{temp_dir}/chunk_{i}_output.json"
                chunk_temp = f"{temp_dir}/chunk_{i}_temp"
                
                future = executor.submit(
                    self._run_chunk, chunk_file, goterms, pathways, 
                    chunk_output, chunk_temp, seqtype, i, cores_per_chunk
                )
                future_to_chunk[future] = (i, chunk_output)
            
            # Collect results with timeout
            completed = 0
            pending_futures = set(future_to_chunk.keys())
            
            try:
                for future in as_completed(future_to_chunk, timeout=parallel_timeout):
                    chunk_id, chunk_output = future_to_chunk[future]
                    completed += 1
                    pending_futures.discard(future)
                    try:
                        result = future.result(timeout=60)  # 单个结果获取超时 60 秒
                        if 'error' in result:
                            errors.append(f"Chunk {chunk_id}: {result['error']}")
                            print(f"  ✗ Chunk {chunk_id} failed: {result['error'][:50]}...")
                        else:
                            results.append(chunk_output)
                            print(f"  ✓ Chunk {chunk_id} finished in {result['duration']:.2f}s ({completed}/{actual_chunks})")
                    except Exception as exc:
                        errors.append(f"Chunk {chunk_id} exception: {str(exc)}")
                        print(f"  ✗ Chunk {chunk_id} exception: {str(exc)[:50]}...")
            except TimeoutError:
                # 整体超时，取消所有未完成的任务
                print(f"\n⚠️  并行执行整体超时 ({parallel_timeout}秒)，取消 {len(pending_futures)} 个未完成的任务...")
                for future in pending_futures:
                    future.cancel()
                    chunk_id, _ = future_to_chunk[future]
                    errors.append(f"Chunk {chunk_id}: cancelled due to overall timeout")
                # 尝试杀死可能残留的 InterProScan 进程
                self._kill_orphan_interproscan_processes()
        
        end_time = datetime.datetime.now()
        total_time = (end_time - start_time).total_seconds()
        
        if errors:
            print(f"\n⚠️  {len(errors)} chunks failed, {len(results)} succeeded")
            if not results:
                self._cleanup_temp_dir(temp_dir)
                return {"error": f"All chunks failed: {'; '.join(errors)}"}
        
        # Merge results
        try:
            self._merge_results(results, save_dir)
            self._cleanup_temp_dir(temp_dir)
            print(f"\n✓ Parallel processing completed in {total_time:.2f} seconds")
            print(f"  Speedup vs single-core estimate: ~{actual_chunks * cores_per_chunk:.1f}x")
            
            result = {
                "output_dir": save_dir, 
                "duration": total_time, 
                "chunks_processed": len(results),
                "total_chunks": actual_chunks
            }
            
            # 如果有部分失败，添加警告信息
            if errors:
                result["partial_failure"] = True
                result["failed_chunks"] = len(errors)
                result["warnings"] = errors
                print(f"  ⚠️  注意: {len(errors)}/{actual_chunks} 个 chunks 失败，结果可能不完整")
            
            return result
        except Exception as e:
            self._cleanup_temp_dir(temp_dir)
            return {"error": f"Failed to merge results: {str(e)}"}
    
    def _run_chunk(self, chunk_file, goterms, pathways, output_file, temp_dir, 
                   seqtype, chunk_id, cores_per_chunk=1):
        """Run a single chunk with specified number of CPU cores."""
        start_time = datetime.datetime.now()
        
        if not os.path.exists(temp_dir):
            os.makedirs(temp_dir)
        
        # Use the specified number of cores for this chunk
        cmd = f"{self.bash_path} -i {chunk_file} -o {output_file} -f JSON --cpu {cores_per_chunk}"
        cmd += f" -T {temp_dir}"
        
        # Disable online pre-calculated match lookup to avoid network issues
        cmd += " -dp"
        
        # Disable residue annotation (significant performance improvement)
        cmd += " -dra"
        
        # Run only Pfam analysis
        cmd += " -appl Pfam"
        
        if goterms:
            cmd += " -goterms"
        if pathways:
            cmd += " -pa"
        if seqtype:
            cmd += " -t p"
        else:
            cmd += " -t n"
        
        # 每个 chunk 超时时间（15分钟）
        chunk_timeout = 900
        
        try:
            # 使用 subprocess.Popen 更精细地控制进程
            # 注意：start_new_session=True 已经会调用 setsid，不需要额外的 preexec_fn
            process = subprocess.Popen(
                cmd,
                shell=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True  # 在新的进程组中运行
            )
            
            try:
                # 等待进程完成，带超时
                stdout, _ = process.communicate(timeout=chunk_timeout)
                returncode = process.returncode
            except subprocess.TimeoutExpired:
                print(f"  ⚠️  Chunk {chunk_id} 超时 ({chunk_timeout}秒)，正在终止...")
                # 安全地终止子进程
                # 使用 process.terminate() 和 process.kill() 而不是 os.killpg()
                # 避免意外终止主进程
                try:
                    # 首先尝试优雅终止
                    process.terminate()
                    try:
                        # 等待最多 5 秒让进程退出
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        # 如果还没退出，强制杀死
                        process.kill()
                        process.wait(timeout=2)
                except Exception as kill_error:
                    print(f"  ⚠️  终止进程失败: {kill_error}")
                return {"error": f"Chunk {chunk_id} timeout after {chunk_timeout} seconds"}
            
            end_time = datetime.datetime.now()
            duration = (end_time - start_time).total_seconds()
            
            if returncode == 0 and os.path.exists(output_file):
                return {"duration": duration}
            else:
                return {"error": f"Command execution failed with return code: {returncode}"}
        except Exception as e:
            return {"error": str(e)}
    
    def _split_fasta(self, fasta_file, chunks, temp_dir):
        """Split a FASTA file into multiple chunks."""
        seqs = self.read_fasta_sequences_with_headers(fasta_file)
        total_seqs = len(seqs)
        
        # Ensure we don't create more chunks than sequences
        actual_chunks = min(chunks, total_seqs)
        chunk_size = math.ceil(total_seqs / actual_chunks)
        
        chunk_files = []
        
        for i in range(actual_chunks):
            start_idx = i * chunk_size
            end_idx = min((i + 1) * chunk_size, total_seqs)
            
            if start_idx >= total_seqs:
                break
            
            chunk_file = f"{temp_dir}/chunk_{i}.fasta"
            with open(chunk_file, 'w') as f:
                for j in range(start_idx, end_idx):
                    header, sequence = seqs[j]
                    f.write(f">{header}\n{sequence}\n")
            
            chunk_files.append(chunk_file)
            print(f"  Created chunk {i}: {end_idx - start_idx} sequences")
        
        return chunk_files
    

    def _merge_results(self, result_files, output_file):
        """
        Merge multiple JSON result files.
        This version is specifically optimized for InterProScan's standard output format,
        merging the list content under the "results" key from all files.
        """
        import json
        
        # Initialize a final dictionary structure. Metadata (like version numbers) will be taken from the first valid file.
        final_merged_data = {}
        # Create an empty list to collect the "results" list content from all chunks
        all_sequence_results = []
        
        is_first_file = True

        for result_file in result_files:
            # Ensure the result file exists and is not empty to prevent errors from empty files due to failed tasks
            if os.path.exists(result_file) and os.path.getsize(result_file) > 0:
                try:
                    with open(result_file, 'r') as f:
                        data = json.load(f)
                        
                        # From the first valid file, copy all metadata (except for "results")
                        if is_first_file:
                            for key, value in data.items():
                                if key != "results":
                                    final_merged_data[key] = value
                            is_first_file = False
                        
                        # Check if the "results" key exists and its value is a list
                        if "results" in data and isinstance(data["results"], list):
                            # Use extend to append the current file's results list to the master list
                            all_sequence_results.extend(data["results"])
                            
                except json.JSONDecodeError:
                    print(f"Warning: Malformed JSON, skipping file: {result_file}")
                except Exception as e:
                    print(f"Warning: An unknown error occurred while processing file {result_file}: {e}")

        # Assign the complete merged results list to the "results" key of the final dictionary
        final_merged_data["results"] = all_sequence_results
        
        # Write the final merged data to the target file
        with open(output_file, 'w') as f:
            json.dump(final_merged_data, f, indent=2)
        
        print(f"Successfully merged {len(result_files)} result files into {output_file}")
        print(f"A total of {len(all_sequence_results)} sequence analysis results were merged.")
    
    
    def _cleanup_temp_dir(self, temp_dir):
        """Clean up the temporary directory."""
        import shutil
        if os.path.exists(temp_dir):
            try:
                shutil.rmtree(temp_dir)
                print(f"Cleaned up temporary directory: {temp_dir}")
            except Exception as e:
                print(f"Failed to clean up temporary directory: {e}")
    
    def _kill_orphan_interproscan_processes(self):
        """
        尝试杀死可能残留的 InterProScan Java 进程。
        这是一个安全措施，用于清理超时后可能遗留的进程。
        注意：这个方法已被禁用，因为 pkill 可能会意外影响其他进程。
        子进程的清理应该由 subprocess 模块自动处理。
        """
        # 禁用此方法，避免意外终止其他进程
        # 如果确实需要清理残留进程，请手动执行：
        # pkill -u $(whoami) -f 'interproscan.*java'
        pass
    
    def read_fasta_sequences_with_headers(self, file_path):
        """Read a FASTA file and return a list of (header, sequence) tuples."""
        sequences = []
        current_header = None
        current_seq = []
        
        with open(file_path, 'r') as f:
            for line in f:
                line = line.strip()
                if line.startswith(">"):
                    if current_header is not None:
                        sequences.append((current_header, "".join(current_seq)))
                    current_header = line[1:]  # Remove '>'
                    current_seq = []
                else:
                    current_seq.append(line)
            
            if current_header is not None:
                sequences.append((current_header, "".join(current_seq)))
        
        return sequences
    
    # TODO
    def is_protein_sequence(self, sequences):
        # A simple heuristic to distinguish protein from nucleotide sequences.
        # This is not foolproof and can be improved.
        # sequence = "".join(sequences)
        # Legal protein characters are more than the typical ATCG/AUCG of nucleotides.
        # if len(set(sequence.upper())) > 6:
        #     return True
        # else:
        #     return False
        return True
        
    
    def read_fasta_to_list(self, file_path):
        sequences = []
        current_header = None
        current_seq = []
        
        with open(file_path, 'r') as f:
            for line in f:
                line = line.strip()
                if line.startswith(">"):
                    if current_header is not None: 
                        sequences.append("".join(current_seq))
                    current_header = line[1:]  
                    current_seq = []
                else:
                    current_seq.append(line)
            
            if current_header is not None:
                sequences.append("".join(current_seq))
        
        return sequences


if __name__ == '__main__':
    # Test code
    print("=== InterProScan Multi-threading Acceleration Test ===")
    
    # Initialize InterproScan, simplified configuration
    interproscan = InterproScan(
        bash_path="interproscan/interproscan-5.75-106.0/interproscan.sh",
        cpu_cores=None,  # Auto-detect
        temp_base_dir="/tmp"  # Specify fast storage as the temporary directory
    )
    
    # Example: Use existing test data
    try:
        from utils.utils import get_protein_sequence_biopython, tofasta
        import pickle

        uids = []
        seqs = []
        
        # If the test file exists, load the test data
        test_file = "your_test_file.fasta"
        if os.path.exists(test_file):
            with open(test_file, "rb") as f:
                datas = pickle.load(f)

            for data in datas[:100]:  # Only take the first 100 entries for testing
                uids.append(data["uniprot_id"])
                seqs.append(data["sequence"])

            fasta_file = "example/protein_go_clean_test.fasta"
            tofasta(fasta_file, uids, seqs)
            
            print(f"Preparing to process {len(seqs)} sequences")
            
            # Run InterProScan - automatically determine if parallel processing is needed
            result = interproscan.run(
                fasta_file=fasta_file,
                goterms=True,
                pathways=True,
                save_dir="output/interproscan_test.json",
                parallel_chunks=None  # Auto-detect optimal parallelism
            )
            
            if 'error' in result:
                print(f"Error during processing: {result['error']}")
            else:
                print(f"Processing complete!")
                print(f"Output file: {result['output_dir']}")
                print(f"Total time: {result['duration']:.2f}s")
                if 'chunks_processed' in result:
                    print(f"Processed {result['chunks_processed']} chunks in parallel")
        
        else:
            print("Test data file not found, skipping test")
            
    except ImportError:
        print("Missing dependency, please ensure the utils.utils module is available")
    except Exception as e:
        print(f"An error occurred during testing: {e}")
